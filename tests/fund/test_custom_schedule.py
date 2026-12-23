"""The «جدول دلخواه» action and a far-off date for subordinated lenders (PLAN §3, §4.3c)."""

import pytest
from django.urls import reverse

from dastbedast.core.jalali import JMonth
from dastbedast.core.schedule import Planned
from dastbedast.fund import services

from .conftest import M, jat
from .test_services import assert_ledger_holds, deposit, loan, pay


@pytest.fixture
def client_op(client, operator):
    client.force_login(operator)
    return client


@pytest.fixture(autouse=True)
def at(monkeypatch):
    def set_today(y, m, d):
        monkeypatch.setattr(services, "today", lambda: jat(y, m, d).date())

    set_today(1405, 8, 25)
    return set_today


def post(client, agreement, **data):
    return client.post(reverse("admin:fund_agreement_schedule", args=[agreement.pk]), {"reason": "agreed", **data})


def test_custom_replaces_only_the_unpaid_part(client_op, opened, operator, borrower):
    ln = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)  # 6 x 5M from 1405/08/30
    pay(opened, borrower, 7 * M, jat(1405, 8, 20), operator)
    page = client_op.get(reverse("admin:fund_agreement_schedule", args=[ln.pk])).content.decode()
    assert "1405/09/30 300,000" in page  # starts from what is still unpaid
    old = ln.active_version
    response = post(client_op, ln, action="custom", rows="1406/02/15 1,300,000\r\n۱۴۰۵/۱۰/۳۰ ۱,۰۰۰,۰۰۰")
    assert response.status_code == 302
    assert ln.plan() == [
        Planned(JMonth(1405, 8).last_day(), 5 * M),
        Planned(JMonth(1405, 9).last_day(), 2 * M),
        Planned(JMonth(1405, 10).last_day(), 10 * M),
        Planned(jat(1406, 2, 15).date(), 13 * M),
    ]
    old.refresh_from_db()
    assert not old.is_active and len(old.plan()) == 6
    assert (ln.active_version.number, ln.active_version.created_by) == (2, operator)
    assert_ledger_holds()


@pytest.mark.parametrize(
    "rows",
    [
        "",
        "1405/10/30 2,999,999",  # does not add up to what is left
        "1405/10/30 3,000,001",
        "1405/10/30 1,500,000\n1405/10/30 1,500,000",
        "1405/10/30 4,000,000\n1405/11/30 -1,000,000",
        "someday 3,000,000",
        "140/10/30 3,000,000",  # mistyped years
        "1045/10/30 3,000,000",
        "1405/08/24 3,000,000",  # yesterday
    ],
)
def test_bad_custom_rows_change_nothing(client_op, opened, operator, borrower, rows):
    ln = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)
    assert post(client_op, ln, action="custom", rows=rows).status_code == 200
    assert ln.schedule_versions.count() == 1


def test_prefilled_rows_with_a_fraction_of_a_toman_can_be_submitted(client_op, opened, operator, borrower):
    ln = loan(opened, borrower, 45_670_068, jat(1405, 7, 10), operator)
    form = client_op.get(reverse("admin:fund_agreement_schedule", args=[ln.pk])).context["form"]
    rows = form["rows"].value()
    assert rows.endswith(".8")
    before = ln.plan()
    assert post(client_op, ln, action="custom", rows=rows).status_code == 302
    assert ln.schedule_versions.count() == 2 and ln.plan() == before


def test_only_dates_already_on_the_schedule_may_be_past(client_op, opened, operator, borrower, at):
    ln = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)
    pay(opened, borrower, 2 * M, jat(1405, 8, 20), operator)
    at(1405, 9, 5)  # the first installment, due 1405/08/30, is part paid and overdue
    # The paid part keeps its past date although every new row is in the future.
    assert post(client_op, ln, action="custom", rows="1405/12/01 2,800,000").status_code == 302
    assert ln.plan()[0] == Planned(JMonth(1405, 8).last_day(), 2 * M)
    # An overdue installment can be left as it is while the rest changes, but no new past date can be typed.
    other = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)
    bad = "1405/08/29 500,000\n1405/12/01 2,500,000"
    assert post(client_op, other, action="custom", rows=bad).status_code == 200
    assert other.schedule_versions.count() == 1
    good = "1405/08/30 500,000\n1405/12/01 2,500,000"
    assert post(client_op, other, action="custom", rows=good).status_code == 302
    assert [c.due_date for c in services.overdue()[-1].missed] == [JMonth(1405, 8).last_day()]


def test_custom_needs_a_reason_and_defer_needs_months(client_op, opened, operator, borrower):
    ln = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)
    assert post(client_op, ln, action="custom", rows="1405/10/30 3,000,000", reason="").status_code == 200
    assert post(client_op, ln, action="defer", months="").status_code == 200
    assert ln.schedule_versions.count() == 1


@pytest.mark.parametrize(
    ("data", "due"),
    [
        ({"action": "balloon", "first_due": "1408/06/10"}, JMonth(1408, 6).last_day()),  # month-end rule, §3
        ({"action": "custom", "rows": "1408/06/10 500,000"}, jat(1408, 6, 10).date()),  # an exact day
    ],
)
def test_subordinated_lender_gets_a_far_off_date(client_op, opened, operator, lender, data, due):
    dep = deposit(opened, lender, 5 * M, jat(1405, 7, 2), operator, subordinated=True)
    assert dep.active_version is None and services.surplus() is not None
    assert post(client_op, dep, **data).status_code == 302
    assert dep.plan() == [Planned(due, 5 * M)]
    assert services.surplus() is None  # a dated lender no longer waits for a surplus
    assert_ledger_holds()
