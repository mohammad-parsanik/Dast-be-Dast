"""Registering a number in the bot, and what happens to messages skipped before the link (PLAN §5.5)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from dastbedast.bot import admin_flow, linking, outbox
from dastbedast.bot.management.commands.run_scheduler import tick
from dastbedast.bot.models import BotSession
from dastbedast.core import bot_flow as bf
from dastbedast.core import reminders as rules
from dastbedast.fund import reminders, services
from dastbedast.fund.models import Agreement, BankAccount, LoanRequest, Person, Reminder, Transaction
from tests.fund.conftest import M
from tests.fund.test_services import deposit, loan, pay

from .conftest import ADMIN_ID, APPLICANT_ID, jat, message
from .test_bot import apply

PHONE = "+989120000000"  # made-up
R = bf.Registration


@pytest.fixture
def known(lender):
    lender.phone = PHONE
    lender.save()
    return lender


@pytest.fixture
def at(monkeypatch):
    def set_today(y, m, d):
        monkeypatch.setattr(services, "today", lambda: jat(y, m, d).date())

    return set_today


def register(bot, user_id=APPLICANT_ID, phone="989120000000", owner=None):
    bot.handle(message(user_id, "/start"))
    bot.handle(message(user_id, bf.REGISTER))
    bot.handle(message(user_id, contact={"phone_number": phone, "user_id": owner or user_id}))


def linked_id(person):
    return Person.objects.get(pk=person.pk).bale_user_id


# --- registering -------------------------------------------------------------------------------------


def test_register_links_once_then_says_so(bot, api, known, caplog):
    with caplog.at_level("INFO"):
        register(bot)
    assert linked_id(known) == APPLICANT_ID
    assert api.last_text(APPLICANT_ID) == bf.registration_reply(R.LINKED).text
    assert api.sent(APPLICANT_ID)[-1]["reply_markup"] == {"remove_keyboard": True}
    assert BotSession.objects.get(bale_user_id=APPLICANT_ID).flow == ""
    assert "9120000000" not in caplog.text and known.name not in caplog.text
    register(bot)
    assert api.last_text(APPLICANT_ID) == bf.registration_reply(R.ALREADY).text
    assert not Reminder.objects.exists() and Person.objects.count() == 1


def test_unknown_number_creates_nobody(bot, api, known):
    register(bot, phone="989129999999")
    assert api.last_text(APPLICANT_ID) == bf.registration_reply(R.UNKNOWN).text
    assert Person.objects.count() == 1 and linked_id(known) is None and not Reminder.objects.exists()


def test_someone_elses_contact_or_typed_number_links_nobody(bot, api, known):
    register(bot, owner=APPLICANT_ID + 1)
    assert BotSession.objects.get(bale_user_id=APPLICANT_ID).step == "register"
    bot.handle(message(APPLICANT_ID, contact={"phone_number": "989120000000"}))  # no owner given
    bot.handle(message(APPLICANT_ID, "09120000000"))
    assert linked_id(known) is None


def test_person_linked_to_another_account_is_never_overwritten(bot, api, bot_admin, known):
    known.bale_user_id = APPLICANT_ID + 1
    known.save()
    register(bot)
    register(bot)  # asking again does not queue a second task the same day
    assert linked_id(known) == APPLICANT_ID + 1
    reply = api.last_text(APPLICANT_ID)
    assert reply == bf.registration_reply(R.CONFLICT).text and known.name not in reply
    task = Reminder.objects.get()
    assert task.template == linking.LINK_CONFLICT and "9120000000" not in task.text
    outbox.deliver(api, None)
    assert known.name in api.last_text(ADMIN_ID) and str(APPLICANT_ID) in api.last_text(ADMIN_ID)
    assert not any(known.name in p["text"] for p in api.sent(APPLICANT_ID))


def test_account_of_another_person_is_not_moved(bot, api, bot_admin, known, borrower):
    borrower.bale_user_id = APPLICANT_ID
    borrower.save()
    register(bot)
    assert linked_id(known) is None and linked_id(borrower) == APPLICANT_ID
    reply = api.last_text(APPLICANT_ID)
    assert reply == bf.registration_reply(R.CONFLICT).text
    outbox.deliver(api, None)
    assert known.name in api.last_text(ADMIN_ID) and borrower.name in api.last_text(ADMIN_ID)


def test_admin_start_and_applicant_under_review_are_unchanged(bot, api, bot_admin):
    bot.handle(message(ADMIN_ID, "/start"))
    assert "منوی مدیریت" in api.last_text(ADMIN_ID)
    bot.handle(message(ADMIN_ID, bf.REGISTER))
    assert api.sent(ADMIN_ID)[-1]["reply_markup"]["keyboard"][0][0]["text"] == admin_flow.IN_INSTALLMENT
    apply(bot)
    bot.handle(message(APPLICANT_ID, "/start"))
    assert f"درخواست شماره {LoanRequest.objects.get().pk}" in api.last_text(APPLICANT_ID)


# --- the same rule for loan applications ---------------------------------------------------------------


def conflict(kind, known, borrower):
    if kind == "person has another account":
        known.bale_user_id = APPLICANT_ID + 1
        known.save()
    else:
        borrower.bale_user_id = APPLICANT_ID
        borrower.phone = "+989120000009" if kind == "account of someone else, number unknown" else None
        borrower.save()
        if kind == "account of someone else, number unknown":
            known.phone = None
            known.save()


CONFLICTS = ["person has another account", "account of someone else", "account of someone else, number unknown"]


def assert_refused(api, people_before):
    assert api.last_text(APPLICANT_ID) == bf.registration_reply(R.CONFLICT).text
    assert list(Person.objects.order_by("pk").values()) == people_before
    assert not LoanRequest.objects.exists() and not BankAccount.objects.exists()
    assert Reminder.objects.get().template == linking.LINK_CONFLICT
    assert BotSession.objects.get(bale_user_id=APPLICANT_ID).flow == ""


@pytest.mark.parametrize("kind", CONFLICTS)
def test_application_with_a_conflict_stops_at_the_phone_step(bot, api, bot_admin, known, borrower, kind):
    conflict(kind, known, borrower)
    before = list(Person.objects.order_by("pk").values())
    for answer in ("/start", bf.APPLY_LOAN, "Test Applicant"):
        bot.handle(message(APPLICANT_ID, answer))
    bot.handle(message(APPLICANT_ID, contact={"phone_number": "989120000000", "user_id": APPLICANT_ID}))
    assert_refused(api, before)


@pytest.mark.parametrize("kind", CONFLICTS)
def test_conflict_that_appears_later_is_caught_at_submit(bot, api, bot_admin, known, borrower, kind):
    for answer in ("/start", bf.APPLY_LOAN):
        bot.handle(message(APPLICANT_ID, answer))
    review = {
        "name": "Test Applicant",
        "phone": PHONE,
        "referrer": "Friend C",
        "relation": "colleague",
        "amount": 20 * M,
        "purpose": "rent",
        "description": "rent",
        "iban": "IR160120000000001234567890",  # made-up, valid checksum
        "holder": "Test Applicant",
        "repayment": "default",
        "notes": "",
    }
    BotSession.objects.get(bale_user_id=APPLICANT_ID).go("apply", "review", review)
    conflict(kind, known, borrower)
    before = list(Person.objects.order_by("pk").values())
    bot.handle(message(APPLICANT_ID, bf.SUBMIT))
    assert_refused(api, before)


@pytest.mark.parametrize("answer", ["/start", bf.CANCEL, "09120000000"])
def test_leaving_or_staying_at_the_phone_step(bot, api, answer):
    for text in ("/start", bf.APPLY_LOAN, "Test Applicant", answer):
        bot.handle(message(APPLICANT_ID, text))
    step = BotSession.objects.get(bale_user_id=APPLICANT_ID).step
    assert step == {"/start": "choose", bf.CANCEL: ""}.get(answer, "phone")


def test_linked_person_without_a_number_can_still_apply(bot, borrower):
    borrower.bale_user_id = APPLICANT_ID
    borrower.save()
    apply(bot)
    borrower.refresh_from_db()
    assert LoanRequest.objects.get().person == borrower and borrower.phone == "+989121234567"


# --- messages skipped before the link ------------------------------------------------------------------


def test_skipped_reminder_goes_out_after_linking_with_todays_amount(
    bot, api, bot_admin, opened, borrower, superuser, at
):
    borrower.phone = PHONE
    borrower.save()
    loan(opened, borrower, 30 * M, jat(1405, 7, 10), superuser)  # first due 1405/08/30, 5M rials
    at(1405, 8, 27)
    tick(api, None, hour=10)
    reminder = Reminder.objects.get(template=rules.DUE_SOON)
    assert reminder.status == "skipped"
    tick(api, None, hour=10)  # still not linked: left alone
    reminder.refresh_from_db()
    assert (reminder.status, reminder.attempts) == ("skipped", 1)

    pay(opened, borrower, 2 * M, jat(1405, 8, 27), superuser)
    register(bot)
    at(1405, 8, 28)
    tick(api, None, hour=10)
    reminder.refresh_from_db()
    assert (reminder.status, reminder.channel) == ("sent", "bot")
    assert "300,000" in api.last_text(APPLICANT_ID)
    before = len(api.sent(APPLICANT_ID))
    tick(api, None, hour=10)
    assert len(api.sent(APPLICANT_ID)) == before


@pytest.mark.parametrize("paid", [True, False])
def test_stale_reminder_is_not_sent_after_linking(bot, api, opened, borrower, superuser, at, paid):
    borrower.phone = PHONE
    borrower.save()
    loan(opened, borrower, 30 * M, jat(1405, 7, 10), superuser)
    at(1405, 8, 28)
    tick(api, None, hour=10)
    register(bot)
    if paid:
        pay(opened, borrower, 5 * M, jat(1405, 8, 28), superuser)
    else:
        at(1405, 9, 10)  # the window has passed
    before = len(api.sent(APPLICANT_ID))
    tick(api, None, hour=10)
    assert len(api.sent(APPLICANT_ID)) == before
    assert Reminder.objects.get(template=rules.DUE_SOON).status == "skipped"


def test_link_typed_in_the_admin_releases_too_but_not_for_the_muted(api, opened, lender, at):
    Agreement.objects.create(
        person=lender, kind="pledge", status="active", principal=2 * M, opened_on=jat(1405, 7, 1).date()
    )
    at(1405, 8, 2)
    tick(api, None, hour=10)
    lender.bale_user_id, lender.muted = APPLICANT_ID, True
    lender.save()
    tick(api, None, hour=10)
    assert not api.sent(APPLICANT_ID)
    lender.muted = False
    lender.save()
    tick(api, None, hour=10)
    assert len(api.sent(APPLICANT_ID)) == 1


@pytest.fixture
def skipped_payout(api, opened, lender, superuser, at):
    deposit(opened, lender, 6 * M, jat(1405, 5, 1), superuser)
    at(1405, 7, 20)
    pay(opened, lender, M, jat(1405, 7, 20), superuser, kind="payout")
    reminders.notify_payout(Transaction.objects.get(kind="payout"), superuser)
    outbox.deliver(api, None)
    reminder = Reminder.objects.get(template=rules.PAYOUT_SENT)
    assert reminder.status == "skipped"
    lender.bale_user_id = APPLICANT_ID
    lender.save()
    return reminder


def test_recent_payout_message_is_released(api, skipped_payout, superuser):
    reminders.generate()
    skipped_payout.refresh_from_db()
    assert skipped_payout.status == "queued" and skipped_payout.created_by == superuser


def test_old_or_reversed_payout_message_stays_skipped(skipped_payout, superuser):
    old = timezone.now() - timedelta(days=reminders.RELEASE_DAYS, hours=1)
    Reminder.objects.filter(pk=skipped_payout.pk).update(created_at=old)
    reminders.generate()
    skipped_payout.refresh_from_db()
    assert skipped_payout.status == "skipped"
    Reminder.objects.filter(pk=skipped_payout.pk).update(created_at=timezone.now())
    services.reverse(Transaction.objects.get(kind="payout"), "wrong", superuser)
    reminders.generate()
    skipped_payout.refresh_from_db()
    assert skipped_payout.status == "skipped"


@pytest.mark.parametrize("deferred_again", [True, False])
def test_deferral_message_is_released_only_for_the_active_schedule(api, opened, lender, superuser, at, deferred_again):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), superuser)
    at(1405, 7, 20)
    services.defer(dep, 1, "cash is short", superuser)
    reminders.notify_deferral(dep, superuser)
    outbox.deliver(api, None)
    if deferred_again:
        services.defer(dep, 1, "still short", superuser)
    lender.bale_user_id = APPLICANT_ID
    lender.save()
    reminders.generate()
    status = Reminder.objects.get(template=rules.PAYOUT_DEFERRED).status
    assert status == ("skipped" if deferred_again else "queued")
