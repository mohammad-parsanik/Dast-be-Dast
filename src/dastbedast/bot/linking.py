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
    try:
        with db_transaction.atomic():
            person = Person.objects.select_for_update().filter(phone=phone).first()
            if person is None:
                return Registration.UNKNOWN
            if person.bale_user_id == bale_user_id:
                return Registration.ALREADY
            holder = Person.objects.filter(bale_user_id=bale_user_id).first()
            if person.bale_user_id is None and holder is None:
                person.bale_user_id = bale_user_id
                person._change_reason = "ثبت شماره در بازو"
                person.save(update_fields=["bale_user_id"])
                log.info("person %s linked via bot", person.pk)
                return Registration.LINKED
    except IntegrityError:  # someone else took this Bale id in the meantime
        person, holder = Person.objects.get(phone=phone), Person.objects.filter(bale_user_id=bale_user_id).first()
    _tell_admins(person, holder, bale_user_id)
    return Registration.CONFLICT


def _tell_admins(person: Person, holder: Person | None, bale_user_id: int) -> None:
    """Queue a task for the admins, at most once a day for the same person and Bale account."""
    lines = [
        "ثبت شماره در بازو نیاز به بررسی دارد و چیزی تغییر نکرد.",
        f"صاحب شماره در پرونده‌ها: {person} (#{person.pk})",
        f"شناسه بله فرستنده: {bale_user_id}",
    ]
    if person.bale_user_id is not None:
        lines.append("این شخص از قبل به شناسه بله دیگری وصل است.")
    if holder is not None:
        lines.append(f"این شناسه بله از قبل به {holder} (#{holder.pk}) وصل است.")
    lines.append("پس از بررسی، «شناسه بله» را در صفحه شخص در پنل اصلاح کنید.")
    Reminder.objects.get_or_create(
        key=f"{LINK_CONFLICT}:p{person.pk}:{bale_user_id}:{timezone.localdate().isoformat()}",
        defaults={
            "person": person,
            "template": LINK_CONFLICT,
            "text": "\n".join(lines),
            "channel": Reminder.Channel.ADMINS,
        },
    )
    log.info("bot link conflict for person %s", person.pk)
