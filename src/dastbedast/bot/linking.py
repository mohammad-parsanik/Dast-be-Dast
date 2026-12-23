"""Link people already on file to their Bale account (PLAN §5.5), by the number Bale verified for them.

A link is only ever added where there was none. Anything that would replace one goes to the admins.
"""

from __future__ import annotations

import logging

from django.db import IntegrityError
from django.db import transaction as db_transaction
from django.utils import timezone

from dastbedast.core.bot_flow import Registration
from dastbedast.fund.models import Person, Reminder

log = logging.getLogger(__name__)

LINK_CONFLICT = "link_conflict"


def register(phone: str, bale_user_id: int) -> Registration:
    """``phone`` must be the sender's own contact, normalised. Never creates a person."""
    person = Person.objects.filter(phone=phone).first()
    if person is None:
        return Registration.UNKNOWN
    if person.bale_user_id == bale_user_id:
        return Registration.ALREADY
    if report_conflict(phone, bale_user_id):
        return Registration.CONFLICT
    try:
        with db_transaction.atomic():
            linked = Person.objects.filter(pk=person.pk, bale_user_id=None).select_for_update().first()
            if linked is not None:
                linked.bale_user_id = bale_user_id
                linked._change_reason = "ثبت شماره در بازو"
                linked.save(update_fields=["bale_user_id"])
                log.info("person %s linked via bot", linked.pk)
                return Registration.LINKED
    except IntegrityError:  # someone else took this Bale id in the meantime
        pass
    report_conflict(phone, bale_user_id)
    return Registration.CONFLICT


def report_conflict(phone: str, bale_user_id: int) -> bool:
    """Whether this verified number and this Bale account point at different people; if so, tell the admins."""
    person = Person.objects.filter(phone=phone).first()
    holder = Person.objects.filter(bale_user_id=bale_user_id).first()
    if person is not None:
        conflict = person.bale_user_id not in (None, bale_user_id) or holder not in (None, person)
    else:  # nobody has this number: fine unless the account's owner is on file with another one
        conflict = holder is not None and bool(holder.phone)
    if conflict:
        _tell_admins(person, holder, bale_user_id)
    return conflict


def _tell_admins(person: Person | None, holder: Person | None, bale_user_id: int) -> None:
    """Queue a task for the admins, at most once a day for the same person and Bale account."""
    lines = [
        "شماره‌ای که در بازو فرستاده شد (ثبت شماره یا درخواست وام) نیاز به بررسی دارد؛ چیزی ثبت نشد.",
        f"صاحب شماره در پرونده‌ها: {person} (#{person.pk})" if person else "این شماره در پرونده‌ها نیست.",
        f"شناسه بله فرستنده: {bale_user_id}",
    ]
    if person is not None and person.bale_user_id is not None:
        lines.append("این شخص از قبل به شناسه بله دیگری وصل است.")
    if holder is not None:
        lines.append(f"این شناسه بله از قبل به {holder} (#{holder.pk}) وصل است.")
    lines.append("پس از بررسی، «شناسه بله» یا «موبایل» را در صفحه شخص در پنل اصلاح کنید.")
    subject = person or holder
    pk = subject.pk if subject else 0
    Reminder.objects.get_or_create(
        key=f"{LINK_CONFLICT}:p{pk}:{bale_user_id}:{timezone.localdate().isoformat()}",
        defaults={
            "person": subject,
            "template": LINK_CONFLICT,
            "text": "\n".join(lines),
            "channel": Reminder.Channel.ADMINS,
        },
    )
    log.info("bot link conflict for person %s", pk)
