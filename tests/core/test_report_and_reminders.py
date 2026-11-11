from datetime import timedelta

from dastbedast.core import reminders as rules
from dastbedast.core.forecast import Pledge
from dastbedast.core.jalali import JMonth
from dastbedast.core.ledger import Kind
from dastbedast.core.report import Entry, actuals
from dastbedast.core.schedule import equal

M = 1_000_000


def test_actuals_by_month_and_kind():
    mehr, aban = JMonth(1405, 7), JMonth(1405, 8)
    entries = [
        Entry(mehr.first_day(), Kind.DEPOSIT, 60 * M),
        Entry(mehr.last_day(), Kind.DISBURSEMENT, 30 * M),
        Entry(aban.first_day(), Kind.INSTALLMENT, 5 * M),
        Entry(aban.last_day(), Kind.INSTALLMENT, 5 * M),
        Entry(aban.last_day(), Kind.FEE, 1000),
        Entry(JMonth(1405, 9).first_day(), Kind.DONATION, M),  # outside the range
    ]
    rows = actuals(entries, mehr, aban)
    assert [r.month for r in rows] == [mehr, aban]
    assert (rows[0].money_in, rows[0].money_out, rows[0].net) == (60 * M, 30 * M, 30 * M)
    assert (rows[1].total(Kind.INSTALLMENT), rows[1].money_out) == (10 * M, 1000)


def test_installment_notice_windows():
    plan = equal(20 * M, 2, JMonth(1405, 8))
    due = plan[0].due_date

    def templates(day, paid=0):
        return [(n.template, n.amount) for n in rules.installment_notices(plan, paid, day)]

    assert templates(due - timedelta(days=4)) == []
    assert templates(due - timedelta(days=3)) == [(rules.DUE_SOON, 10 * M)]
    assert templates(due) == [(rules.DUE_TODAY, 10 * M)]
    assert templates(due + timedelta(days=2)) == [(rules.DUE_TODAY, 10 * M)]
    assert templates(due + timedelta(days=3)) == [(rules.FOLLOW_UP, 10 * M)]
    # a part payment reminds about the rest only; a paid installment about nothing
    assert templates(due, paid=4 * M) == [(rules.DUE_TODAY, 6 * M)]
    assert templates(due, paid=10 * M) == []


def test_pledge_notice_only_at_start_of_month_and_for_what_is_left():
    month = JMonth(1405, 8)
    pledge = Pledge(2 * M, JMonth(1405, 7), received_this_month=M // 2)
    assert rules.pledge_notice(pledge, month.first_day()) == 2 * M - M // 2
    assert rules.pledge_notice(pledge, month.first_day() + timedelta(days=rules.PLEDGE_WINDOW_DAYS)) is None
    assert rules.pledge_notice(Pledge(2 * M, month, received_this_month=2 * M), month.first_day()) is None
    assert rules.pledge_notice(Pledge(2 * M, month.plus(1)), month.first_day()) is None


def test_render_fills_known_placeholders_only():
    text = rules.render("{name}: {amount} — {due_date} {other} {name.__class__}", {"name": "A", "amount": "1"})
    assert text == "A: 1 —  {other} {name.__class__}"
    assert set(rules.DEFAULT_TEMPLATES) == set(rules.LABELS)
