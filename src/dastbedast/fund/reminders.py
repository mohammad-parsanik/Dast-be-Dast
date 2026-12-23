"""Queue reminders into the outbox (PLAN §5.5). Sending is the scheduler's job (``bot.outbox``).

Every reminder has a unique key, so running this any number of times queues each one once.

A reminder skipped because the person had no channel gets a second chance once they are linked to the bot:
it is released if the rule that made it would still queue it today. For the scheduled reminders that is
their usual window; for messages an admin asked for, ``RELEASE_DAYS`` from when they were queued, provided
the payout was not reversed and the deferred schedule is still the active one. Anything else stays skipped.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, timedelta

from django.utils import timezone

from dastbedast.core import ledger
from dastbedast.core import reminders as rules
from dastbedast.core import schedule as sch
from dastbedast.core.jalali import JMonth, format_jalali
from dastbedast.core.money import format_tomans

from . import services
from .models import Agreement, MessageTemplate, Person, Reminder, Transaction

RELEASE_DAYS = 7


def template_text(key: str) -> str:
    custom = MessageTemplate.objects.filter(key=key).first()
    return custom.text if custom else rules.DEFAULT_TEMPLATES[key]


def queue(
    key: str,
    template: str,
    person: Person,
    values: Mapping[str, str],
    agreement: Agreement | None = None,
    user: services.UserLike | None = None,
) -> Reminder | None:
    """Queue one message unless it was queued before. Muted people only skip messages addressed to them.

    A message that was skipped for lack of a channel is released, with fresh wording, if the person is now
    linked to the bot; callers only ask for messages that are still relevant. A failed message in
    ``rules.KEEP_TRYING`` whose normal retries are used up is queued for one more attempt a day.
    """
    to_admins = template == rules.FOLLOW_UP
    if person.muted and not to_admins:
        return None
    text = rules.render(template_text(template), {"name": person.name, **values})
    existing = Reminder.objects.filter(key=key).first()
    if existing is not None:
        if person.bale_user_id is None:
            return None
        now = timezone.now()
        if (
            existing.status == Reminder.Status.FAILED
            and template in rules.KEEP_TRYING
            and rules.gave_up(existing.attempts, now - existing.created_at)
            and (existing.next_attempt_at is None or existing.next_attempt_at <= now)
        ):
            existing.status, existing.text = Reminder.Status.QUEUED, text
            existing.save(update_fields=["status", "text"])
            return existing
        released = Reminder.objects.filter(pk=existing.pk, status=Reminder.Status.SKIPPED).update(
            status=Reminder.Status.QUEUED, text=text, attempts=0, error="", created_at=now, next_attempt_at=None
        )
        if not released:
            return None
        existing.refresh_from_db()
        return existing
    reminder, created = Reminder.objects.get_or_create(
        key=key,
        defaults={
            "person": person,
            "agreement": agreement,
            "template": template,
            "text": text,
            "channel": Reminder.Channel.ADMINS if to_admins else "",
            "created_by": services._user(user),
        },
    )
    return reminder if created else None


def generate(on: date | None = None) -> int:
    """Queue what is due today: borrower reminders, follow-ups, sponsor reminders and lender welcomes."""
    on = on or services.today()
    count = release_requested() + welcome_lenders()
    for a in services.active_agreements(Agreement.Kind.LOAN):
        for n in rules.installment_notices(a.plan(), services.paid_total(a), on):
            values = {"amount": format_tomans(n.amount), "due_date": format_jalali(n.due_date)}
            count += bool(queue(f"{n.template}:a{a.pk}:{n.due_date.isoformat()}", n.template, a.person, values, a))
    month = JMonth.of(on)
    for a, pledge in services.pledges(on):
        amount = rules.pledge_notice(pledge, on)
        if amount:
            values = {"amount": format_tomans(amount), "month": str(month)}
            count += bool(queue(f"{rules.PLEDGE_MONTH}:a{a.pk}:{month}", rules.PLEDGE_MONTH, a.person, values, a))
    return count


def welcome_lenders() -> int:
    """PLAN §4.1: tell each lender once that the fund carries risk.

    A deposit agreement is active only while its deposit is confirmed, so this fires on the first pass where
    the lender both has one and is linked to the bot, in whichever order that happened.
    """
    lenders = Person.objects.filter(
        bale_user_id__isnull=False, agreements__kind=Agreement.Kind.DEPOSIT, agreements__status=Agreement.Status.ACTIVE
    ).distinct()
    return sum(bool(queue(f"{rules.LENDER_WELCOME}:p{p.pk}", rules.LENDER_WELCOME, p, {})) for p in lenders)


def release_requested() -> int:
    """Second chance for skipped messages an admin asked for (see the module docstring)."""
    skipped = Reminder.objects.filter(
        status=Reminder.Status.SKIPPED,
        template__in=[rules.PAYOUT_SENT, rules.PAYOUT_DEFERRED],
        person__bale_user_id__isnull=False,
        created_at__gte=timezone.now() - timedelta(days=RELEASE_DAYS),
    ).select_related("agreement__person")
    count = 0
    for r in skipped:
        if r.template == rules.PAYOUT_SENT:
            tx = Transaction.objects.filter(pk=int(r.key.rpartition(":t")[2])).first()
            count += bool(tx and notify_payout(tx, None))
        elif r.agreement is not None:
            version = r.agreement.active_version
            if version is not None and r.key == _deferral_key(version.pk):
                count += bool(notify_deferral(r.agreement, None))
    return count


def _deferral_key(version_pk: int) -> str:
    return f"{rules.PAYOUT_DEFERRED}:v{version_pk}"


def notify_payout(tx: Transaction, user: services.UserLike | None) -> Reminder | None:
    """Tell a lender their payout was sent. Only when an admin asks for it."""
    if not tx.is_confirmed or tx.kind != ledger.Kind.PAYOUT or tx.person is None:
        return None
    if tx.is_reversal or hasattr(tx, "reversal"):
        return None
    values = {"amount": format_tomans(tx.amount)}
    return queue(f"{rules.PAYOUT_SENT}:t{tx.pk}", rules.PAYOUT_SENT, tx.person, values, tx.agreement, user)


def notify_deferral(agreement: Agreement, user: services.UserLike | None) -> Reminder | None:
    """Tell a lender their next payout moved to a new date. Only when an admin asks for it."""
    version = agreement.active_version
    unpaid = sch.unpaid_part(agreement.plan(), services.paid_total(agreement))
    if version is None or not unpaid:
        return None
    values = {"amount": format_tomans(unpaid[0].amount), "due_date": format_jalali(unpaid[0].due_date)}
    return queue(_deferral_key(version.pk), rules.PAYOUT_DEFERRED, agreement.person, values, agreement, user)
