"""Queue reminders into the outbox (PLAN §5.5). Sending is the scheduler's job (``bot.outbox``).

Every reminder has a unique key, so running this any number of times queues each one once.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from dastbedast.core import ledger
from dastbedast.core import reminders as rules
from dastbedast.core import schedule as sch
from dastbedast.core.jalali import JMonth, format_jalali
from dastbedast.core.money import format_tomans

from . import services
from .models import Agreement, MessageTemplate, Person, Reminder, Transaction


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
    """Queue one message unless it was queued before. Muted people only skip messages addressed to them."""
    to_admins = template == rules.FOLLOW_UP
    if (person.muted and not to_admins) or Reminder.objects.filter(key=key).exists():
        return None
    reminder, created = Reminder.objects.get_or_create(
        key=key,
        defaults={
            "person": person,
            "agreement": agreement,
            "template": template,
            "text": rules.render(template_text(template), {"name": person.name, **values}),
            "channel": Reminder.Channel.ADMINS if to_admins else "",
            "created_by": services._user(user),
        },
    )
    return reminder if created else None


def generate(on: date | None = None) -> int:
    """Queue what is due today: borrower reminders, operator follow-ups and sponsor reminders."""
    on = on or services.today()
    count = 0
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


def notify_payout(tx: Transaction, user: services.UserLike | None) -> Reminder | None:
    """Tell a lender their payout was sent. Only when an admin asks for it."""
    if not tx.is_confirmed or tx.kind != ledger.Kind.PAYOUT or tx.is_reversal or tx.person is None:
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
    key = f"{rules.PAYOUT_DEFERRED}:v{version.pk}"
    return queue(key, rules.PAYOUT_DEFERRED, agreement.person, values, agreement, user)
