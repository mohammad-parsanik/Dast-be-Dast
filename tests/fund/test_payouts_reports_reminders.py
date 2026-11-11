"""Payout tick-list, actuals, deferral what-if, and the reminder queue (PLAN §4.1, §5.2, §5.4, §5.5)."""

import pytest
from django.urls import reverse

from dastbedast.core import reminders as rules
from dastbedast.core.jalali import JMonth
from dastbedast.core.ledger import Kind
from dastbedast.fund import reminders, services
from dastbedast.fund.models import Agreement, BankAccount, LoanRequest, MessageTemplate, Reminder, Transaction

from .conftest import M, jat
from .test_services import assert_ledger_holds, deposit, loan, pay

IBAN = "IR160120000000001234567890"  # made-up, valid checksum


@pytest.fixture
def client_op(client, operator):
    client.force_login(operator)
    return client


@pytest.fixture
def at(monkeypatch):
    def set_today(y, m, d):
        monkeypatch.setattr(services, "today", lambda: jat(y, m, d).date())

    return set_today


def approved_loan(person, amount, user):
    request = LoanRequest.objects.create(person=person, requested_amount=amount, purpose="medical")
    services.approve_referrer(request, user)
    return services.approve_loan(request, None, user)


# --- payout list -------------------------------------------------------------------------------------


def test_record_payouts_for_lender_and_pending_loan(opened, operator, lender, borrower, at):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), operator)  # first payout due end of 1405/07
    ln = approved_loan(borrower, 3 * M, operator)
    at(1405, 7, 20)
    items = services.payout_items(JMonth(1405, 7))
    assert {(i.key, i.amount) for i in items} == {(f"p{dep.pk}", M), (f"d{ln.pk}", 3 * M)}

    results = services.record_payouts([i.key for i in items], opened, jat(1405, 7, 20), operator, True)
    assert len(results) == 2 and all(r.transaction.is_confirmed for r in results)
    assert services.paid_total(dep) == M
    ln.refresh_from_db()
    assert ln.status == "active" and ln.plan()
    assert services.payout_items(JMonth(1405, 7)) == []
    assert_ledger_holds()


def test_record_payouts_is_all_or_nothing_and_ignores_unknown_rows(opened, operator, lender, at):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), operator)
    at(1405, 7, 20)
    with pytest.raises(services.ServiceError):
        services.record_payouts([f"p{dep.pk}", "p999"], opened, jat(1405, 7, 20), operator, True)
    assert not Transaction.objects.filter(kind="payout").exists()
    with pytest.raises(services.ServiceError):
        services.record_payouts([], opened, jat(1405, 7, 20), operator, True)


def test_draft_payout_blocks_a_second_tick(opened, operator, lender, at):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), operator)
    at(1405, 7, 20)
    (result,) = services.record_payouts([f"p{dep.pk}"], opened, jat(1405, 7, 20), operator, False)
    assert not result.transaction.is_confirmed and services.paid_total(dep) == 0
    with pytest.raises(services.ServiceError):
        services.record_payouts([f"p{dep.pk}"], opened, jat(1405, 7, 20), operator, True)
    services.confirm(result.transaction, operator)
    assert services.paid_total(dep) == M


def test_payouts_page(client_op, opened, operator, lender, at):
    BankAccount.objects.create(person=lender, iban=IBAN, holder_name="Lender A")
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), operator)
    at(1405, 7, 20)
    url = reverse("fund_payouts")
    page = client_op.get(url).content.decode()
    assert f'value="p{dep.pk}"' in page and "IR16…7890" in page and IBAN not in page
    data = {"fund_account": opened.pk, "occurred_at": "1405/07/20 10:00", "confirm_now": "on", "notify": "on"}
    assert client_op.post(url, data).status_code == 200  # nothing ticked: an error, nothing recorded
    assert not Transaction.objects.filter(kind="payout").exists()
    assert client_op.post(url, {**data, "row": [f"p{dep.pk}"]}).status_code == 302
    tx = Transaction.objects.get(kind="payout")
    assert tx.is_confirmed and tx.amount == M and tx.confirmed_by == operator
    assert Reminder.objects.get().key == f"payout_sent:t{tx.pk}"


def test_payouts_page_needs_permission(client, db, opened):
    from django.contrib.auth.models import User

    client.force_login(User.objects.create_user("viewer", password="x", is_staff=True))
    assert client.get(reverse("fund_payouts")).status_code == 403
    assert client.get(reverse("fund_deferral")).status_code == 403


# --- actuals and what-if -----------------------------------------------------------------------------


def test_monthly_actuals_skip_opening_and_reversed(opened, operator, lender, borrower, at):
    deposit(opened, lender, 60 * M, jat(1405, 7, 10), operator)
    loan(opened, borrower, 30 * M, jat(1405, 7, 12), operator)
    pay(opened, borrower, 5 * M, jat(1405, 8, 20), operator)
    wrong = pay(opened, borrower, 7 * M, jat(1405, 8, 21), operator).transaction
    services.reverse(wrong, "typo", operator)
    at(1405, 8, 25)
    rows = services.monthly_actuals(months=3)
    assert [str(r.month) for r in rows] == ["1405/06", "1405/07", "1405/08"]
    assert (rows[0].money_in, rows[0].money_out) == (0, 0)
    assert (rows[1].money_in, rows[1].total(Kind.DISBURSEMENT)) == (60 * M, 30 * M)  # the 10M opening is not a flow
    assert (rows[2].total(Kind.INSTALLMENT), rows[2].money_out) == (5 * M, 0)


def test_forecast_deferral_preview_changes_nothing(opened, operator, lender, at):
    dep = deposit(opened, lender, 60 * M, jat(1405, 7, 10), operator)  # payouts 1405/09 … 1406/02
    at(1405, 8, 1)
    before = services.monthly_forecast(horizon=8)
    after = services.monthly_forecast(horizon=8, deferrals={dep.pk: 2})
    assert [r.expected_out for r in before.rows[:4]] == [0, 10 * M, 10 * M, 10 * M]
    assert [r.expected_out for r in after.rows[:4]] == [0, 0, 0, 10 * M]
    assert dep.schedule_versions.count() == 1


def test_deferral_tool_preview_then_apply(client_op, opened, operator, lender, at):
    dep = deposit(opened, lender, 60 * M, jat(1405, 7, 10), operator)
    at(1405, 9, 5)
    url = reverse("fund_deferral") + "?month=1405-09"
    assert f'value="{dep.pk}"' in client_op.get(url).content.decode()
    data = {"row": [dep.pk], "months": 2, "reason": "", "do": "preview"}
    page = client_op.post(url, data).content.decode()
    assert "نقد پس از تعویق" in page and dep.schedule_versions.count() == 1
    # applying needs a reason
    assert client_op.post(url, {**data, "do": "apply"}).status_code == 200
    assert dep.schedule_versions.count() == 1
    response = client_op.post(url, {**data, "do": "apply", "reason": "cash is short", "notify": "on"})
    assert response.status_code == 302
    assert dep.schedule_versions.count() == 2
    assert dep.plan()[0].due_date == JMonth(1405, 11).last_day()
    reminder = Reminder.objects.get()
    assert reminder.template == rules.PAYOUT_DEFERRED and "1405/11/30" in reminder.text


def test_dashboard_shows_actuals_and_tool_links(client_op, opened, operator, lender, at):
    deposit(opened, lender, 60 * M, jat(1405, 7, 10), operator)
    at(1405, 7, 20)
    page = client_op.get(reverse("fund_dashboard")).content.decode()
    assert "ورودی و خروجی واقعی" in page and reverse("fund_deferral") in page and reverse("fund_payouts") in page


# --- reminder queue ----------------------------------------------------------------------------------


def test_generate_is_idempotent_and_follows_the_due_date(opened, operator, borrower, at):
    ln = loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)  # first due 1405/08/30
    at(1405, 8, 20)
    assert reminders.generate() == 0
    at(1405, 8, 28)
    assert reminders.generate() == 1 and reminders.generate() == 0
    soon = Reminder.objects.get()
    assert (soon.template, soon.person, soon.agreement, soon.status) == (rules.DUE_SOON, borrower, ln, "queued")
    assert "Borrower B" in soon.text and "500,000" in soon.text and "1405/08/30" in soon.text
    at(1405, 8, 30)
    assert reminders.generate() == 1
    at(1405, 9, 3)
    assert reminders.generate() == 1
    follow_up = Reminder.objects.get(template=rules.FOLLOW_UP)
    assert follow_up.channel == Reminder.Channel.ADMINS
    assert Reminder.objects.count() == 3


def test_paid_installment_and_muted_person_get_no_reminder(opened, operator, borrower, at):
    loan(opened, borrower, 30 * M, jat(1405, 7, 10), operator)
    borrower.muted = True
    borrower.save()
    at(1405, 8, 28)
    assert reminders.generate() == 0
    at(1405, 9, 3)  # the operators' follow-up task is not silenced by the mute switch
    assert reminders.generate() == 1 and Reminder.objects.get().template == rules.FOLLOW_UP
    borrower.muted = False
    borrower.save()
    pay(opened, borrower, 5 * M, jat(1405, 9, 3), operator)
    at(1405, 9, 28)  # second installment is 3 days away; the first is paid
    assert reminders.generate() == 1
    assert Reminder.objects.filter(template=rules.DUE_SOON).count() == 1


def test_sponsor_reminder_once_a_month_with_custom_wording(opened, operator, lender, at):
    Agreement.objects.create(
        person=lender, kind="pledge", status="active", principal=2 * M, opened_on=jat(1405, 7, 1).date()
    )
    MessageTemplate.objects.create(key=rules.PLEDGE_MONTH, text="{name} / {amount} / {month}")
    at(1405, 8, 2)
    assert reminders.generate() == 1 and reminders.generate() == 0
    assert Reminder.objects.get().text == "Lender A / 200,000 / 1405/08"
    at(1405, 8, 10)
    assert reminders.generate() == 0
    pay(opened, lender, 2 * M, jat(1405, 9, 1), operator, kind="pledge")
    at(1405, 9, 2)  # already received this month
    assert reminders.generate() == 0


def test_notify_payout_only_for_confirmed_payouts_and_once(opened, operator, lender, at):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), operator)
    at(1405, 7, 20)
    assert reminders.notify_payout(Transaction.objects.get(kind="deposit"), operator) is None
    (result,) = services.record_payouts([f"p{dep.pk}"], opened, jat(1405, 7, 20), operator, True)
    assert reminders.notify_payout(result.transaction, operator).created_by == operator
    assert reminders.notify_payout(result.transaction, operator) is None
