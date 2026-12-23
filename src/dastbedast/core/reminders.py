"""Which reminders are due, and their default wording (PLAN §5.5). Amounts in messages are tomans."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

import jdatetime

from .forecast import Pledge
from .jalali import JMonth
from .schedule import Planned, cover

DUE_SOON = "due_soon"
DUE_TODAY = "due_today"
FOLLOW_UP = "follow_up"  # goes to the admins, not the borrower
PLEDGE_MONTH = "pledge_month"
PAYOUT_SENT = "payout_sent"
PAYOUT_DEFERRED = "payout_deferred"
LENDER_WELCOME = "lender_welcome"

LEAD_DAYS = 3  # borrower is reminded this many days before the due date
GRACE_DAYS = 3  # ...and this many days after it, the operators get a follow-up task
PLEDGE_WINDOW_DAYS = 5  # sponsors are reminded in the first days of the Jalali month

# After a failed attempt, wait this long before the next one: a short outage must not use them all up.
RETRY_DELAYS = (timedelta(minutes=10), timedelta(hours=1), timedelta(hours=3), timedelta(hours=6))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
RETRY_WINDOW = timedelta(days=1)  # a reminder that could not be sent within a day is stale: leave it failed
KEEP_TRYING = frozenset({LENDER_WELCOME})  # never stale: once the window is over, retried daily until sent

LABELS = {
    DUE_SOON: "قسط: ۳ روز مانده به سررسید",
    DUE_TODAY: "قسط: روز سررسید",
    FOLLOW_UP: "پیگیری قسط عقب‌افتاده (برای مدیران)",
    PLEDGE_MONTH: "یادآوری کمک ماهانه حامی",
    PAYOUT_SENT: "اطلاع واریز به وام‌دهنده",
    PAYOUT_DEFERRED: "اطلاع تعویق بازپرداخت وام‌دهنده",
    LENDER_WELCOME: "خوشامد به وام‌دهنده و توضیح ریسک",
}

DEFAULT_TEMPLATES = {
    DUE_SOON: (
        "{name} عزیز، سلام.\nقسط {amount} تومانی شما در صندوق «دست به دست» در تاریخ {due_date} سررسید می‌شود.\n"
        "سپاس از همراهی شما."
    ),
    DUE_TODAY: (
        "{name} عزیز، سلام.\nسررسید قسط {amount} تومانی شما در صندوق «دست به دست» {due_date} است.\n"
        "اگر پرداخت کرده‌اید، این پیام را نادیده بگیرید."
    ),
    FOLLOW_UP: "پیگیری لازم است: قسط {amount} تومانی {name} با سررسید {due_date} هنوز پرداخت نشده است.",
    PLEDGE_MONTH: (
        "{name} عزیز، سلام.\nیادآوری کمک ماهانه {amount} تومانی شما به صندوق «دست به دست» برای ماه {month}.\n"
        "سپاس از همراهی شما."
    ),
    PAYOUT_SENT: "{name} عزیز، سلام.\nمبلغ {amount} تومان از طرف صندوق «دست به دست» به حساب شما واریز شد.",
    PAYOUT_DEFERRED: (
        "{name} عزیز، سلام.\nبا پوزش، بازپرداخت {amount} تومانی شما به {due_date} موکول شد.\nسپاس از صبوری شما."
    ),
    LENDER_WELCOME: (
        "{name} عزیز، سلام.\nاز اینکه به صندوق قرض‌الحسنه «دست به دست» قرض داده‌اید سپاسگزاریم.\n"
        "پول شما بدون سود به کسانی وام داده می‌شود که نیاز ضروری دارند. این کار ریسک دارد: اگر وام‌گیرنده‌ها "
        "قسط‌هایشان را دیر بدهند یا نتوانند بدهند، ممکن است بازپرداخت شما عقب بیفتد یا بخشی از آن برنگردد.\n"
        "اگر پرسشی دارید با مدیر صندوق تماس بگیرید."
    ),
}

PLACEHOLDERS = ("name", "amount", "due_date", "month")


def render(template: str, values: Mapping[str, str]) -> str:
    """Fill ``{name}``-style placeholders. Plain replacement: templates are admin-edited text, not code."""
    for key in PLACEHOLDERS:
        template = template.replace("{" + key + "}", values.get(key, ""))
    return template


@dataclass(frozen=True)
class Notice:
    template: str
    due_date: date
    amount: int


def retry_delay(attempts: int, age: timedelta) -> timedelta:
    """How long to wait after the ``attempts``-th failure of a message queued ``age`` ago."""
    if attempts <= len(RETRY_DELAYS) and age < RETRY_WINDOW:
        return RETRY_DELAYS[max(attempts, 1) - 1]
    return RETRY_WINDOW


def gave_up(attempts: int, age: timedelta) -> bool:
    return attempts >= MAX_ATTEMPTS or age > RETRY_WINDOW


def installment_notices(plan: Sequence[Planned], paid_total: int, today: date) -> list[Notice]:
    """Reminders that apply today to a loan's unpaid installments.

    Windows rather than exact days, so a day on which the scheduler did not run loses nothing; sending
    each one only once is the caller's job (the reminder log).
    """
    result = []
    for c in cover(plan, paid_total):
        if c.is_paid:
            continue
        days_left = (c.due_date - today).days
        if 0 < days_left <= LEAD_DAYS:
            result.append(Notice(DUE_SOON, c.due_date, c.remaining))
        elif -GRACE_DAYS < days_left <= 0:
            result.append(Notice(DUE_TODAY, c.due_date, c.remaining))
        elif days_left <= -GRACE_DAYS:
            result.append(Notice(FOLLOW_UP, c.due_date, c.remaining))
    return result


def pledge_notice(pledge: Pledge, today: date) -> int | None:
    """The amount to remind a sponsor about at the start of the month, or ``None``."""
    if jdatetime.date.fromgregorian(date=today).day > PLEDGE_WINDOW_DAYS:
        return None
    month = JMonth.of(today)
    return pledge.expected(month, month) or None
