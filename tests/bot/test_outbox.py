"""Reminder delivery, the scheduler pass, the Safir client, and the bot's payout list."""

import pytest

from dastbedast.bot import admin_flow, outbox
from dastbedast.bot.bale import BaleError
from dastbedast.bot.management.commands.run_scheduler import tick
from dastbedast.bot.safir import SafirClient, SafirError
from dastbedast.core import reminders as rules
from dastbedast.fund import reminders, services
from dastbedast.fund.models import Reminder, Transaction
from tests.fund.conftest import M
from tests.fund.test_services import deposit, loan

from .conftest import ADMIN_ID, APPLICANT_ID, callback, jat, message

PHONE = "+989120000000"  # made-up


class FakeSafir:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def send(self, phone, text):
        if self.fail:
            raise SafirError(500, "down")
        self.sent.append((phone, text))
        return "1"


def queue(person, key="k1"):
    return reminders.queue(key, rules.DUE_SOON, person, {"amount": "1", "due_date": "1405/08/30"})


def test_bot_is_preferred_and_nothing_is_sent_twice(api, db, borrower):
    borrower.bale_user_id, borrower.phone = APPLICANT_ID, PHONE
    borrower.save()
    queue(borrower)
    safir = FakeSafir()
    assert outbox.deliver(api, safir) == (1, 0)
    assert outbox.deliver(api, safir) == (0, 0)
    reminder = Reminder.objects.get()
    assert (reminder.status, reminder.channel, reminder.attempts) == ("sent", "bot", 1)
    assert len(api.sent(APPLICANT_ID)) == 1 and not safir.sent
    assert queue(borrower) is None  # same key: never queued again


def test_safir_is_the_fallback_by_phone(api, db, borrower, lender):
    borrower.bale_user_id, borrower.phone = APPLICANT_ID, PHONE
    borrower.save()
    lender.phone = "+989120000001"
    lender.save()
    queue(borrower, "k1")
    queue(lender, "k2")  # never started the bot

    def blocked(method, **params):
        raise BaleError(method, 403, "blocked")

    api.call = blocked
    safir = FakeSafir()
    assert outbox.deliver(api, safir) == (2, 0)
    assert {p for p, _ in safir.sent} == {PHONE, "+989120000001"}
    assert set(Reminder.objects.values_list("channel", flat=True)) == {"safir"}


def test_no_channel_is_logged_and_failures_retry_up_to_a_limit(api, db, borrower, lender):
    queue(borrower, "k1")  # no bot, no phone
    lender.phone = PHONE
    lender.save()
    queue(lender, "k2")
    assert outbox.deliver(api, None) == (0, 2)  # Safir not configured
    assert set(Reminder.objects.values_list("status", "error")) == {("skipped", "no channel")}

    Reminder.objects.all().delete()
    queue(lender, "k3")
    down = FakeSafir(fail=True)
    for _ in range(outbox.MAX_ATTEMPTS + 2):
        outbox.deliver(api, down)
    failed = Reminder.objects.get()
    assert (failed.status, failed.attempts, failed.error) == ("failed", outbox.MAX_ATTEMPTS, "safir 500")


def test_follow_up_and_digest_go_to_admins_once_a_day(api, bot_admin, opened, borrower, superuser, monkeypatch):
    loan(opened, borrower, 30 * M, jat(1405, 7, 10), superuser)
    monkeypatch.setattr(services, "today", lambda: jat(1405, 9, 3).date())
    assert tick(api, None, hour=3) is None  # outside sending hours: nothing queued, nothing sent
    assert not Reminder.objects.exists()
    assert tick(api, None, hour=10) == (2, 0)
    texts = [p["text"] for p in api.sent(ADMIN_ID)]
    assert any("پیگیری" in t and "Borrower B" in t for t in texts) and any("خلاصه روز" in t for t in texts)
    assert not api.sent(APPLICANT_ID)
    assert tick(api, None, hour=11) == (0, 0)


# --- Safir client ----------------------------------------------------------------------------------


def safir_with(responses, monkeypatch):
    client = SafirClient("secret-key", 42, sleep=lambda s: None, rate_per_sec=1000)
    payloads = []

    def fake_post(payload):
        payloads.append(payload)
        return responses.pop(0)

    monkeypatch.setattr(client, "_post", fake_post)
    return client, payloads


def test_safir_payload_and_retry(monkeypatch):
    client, payloads = safir_with([(502, {}), (200, {"message_id": 9})], monkeypatch)
    assert client.send(PHONE, "hi") == "9"
    assert payloads[1] == {"bot_id": 42, "phone_number": "989120000000", "message_data": {"message": {"text": "hi"}}}


def test_safir_does_not_retry_client_errors_or_leak(monkeypatch):
    client, payloads = safir_with([(403, {})], monkeypatch)
    with pytest.raises(SafirError) as exc:
        client.send(PHONE, "hi")
    assert exc.value.code == 403 and len(payloads) == 1
    assert "secret-key" not in str(exc.value) and "9120000000" not in str(exc.value)
    with pytest.raises(ValueError):
        SafirClient("", 0)


# --- payout list in the bot ------------------------------------------------------------------------


def test_admin_ticks_payout_list(bot, api, bot_admin, opened, lender, superuser):
    dep = deposit(opened, lender, 6 * M, jat(1405, 5, 1), superuser)  # first payout due end of 1405/07
    bot.handle(message(ADMIN_ID, admin_flow.PAYLIST))
    assert f"pl:p{dep.pk}" in api.buttons(ADMIN_ID)
    bot.handle(callback(ADMIN_ID, "plgo"))  # nothing ticked yet: the list is shown again
    assert not Transaction.objects.filter(kind="payout").exists()
    bot.handle(callback(ADMIN_ID, f"pl:p{dep.pk}"))
    assert "☑" in api.sent(ADMIN_ID)[-1]["reply_markup"]["inline_keyboard"][0][0]["text"]
    bot.handle(callback(ADMIN_ID, "plgo"))
    assert "pok" in api.buttons(ADMIN_ID) and "100,000" in api.last_text(ADMIN_ID)
    bot.handle(callback(ADMIN_ID, "pok"))
    tx = Transaction.objects.get(kind="payout")
    assert tx.is_confirmed and tx.amount == M and tx.confirmed_by == bot_admin
    assert services.paid_total(dep) == M
    bot.handle(callback(ADMIN_ID, "pok"))  # a second tap on the old button records nothing
    assert Transaction.objects.filter(kind="payout").count() == 1
    bot.handle(message(ADMIN_ID, admin_flow.PAYLIST))
    assert "نمانده" in api.last_text(ADMIN_ID)
