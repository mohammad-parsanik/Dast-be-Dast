"""The onboarding message telling lenders the fund carries risk (PLAN §4.1)."""

import pytest

from dastbedast.bot.management.commands.run_scheduler import tick
from dastbedast.core import reminders as rules
from dastbedast.fund import reminders, services
from dastbedast.fund.models import Agreement, MessageTemplate, Reminder, Transaction
from tests.fund.conftest import M
from tests.fund.test_services import deposit

from .conftest import APPLICANT_ID, jat


def link(person):
    person.bale_user_id = APPLICANT_ID
    person.save()


def welcomes():
    return Reminder.objects.filter(template=rules.LENDER_WELCOME)


@pytest.mark.parametrize("linked_first", [True, False])
def test_sent_once_when_linked_and_deposited(api, opened, lender, superuser, linked_first):
    steps = [lambda: link(lender), lambda: deposit(opened, lender, 6 * M, jat(1405, 7, 10), superuser)]
    first, second = steps if linked_first else reversed(steps)
    first()
    tick(api, None, hour=10)
    assert not welcomes().exists()
    second()
    tick(api, None, hour=10)
    assert welcomes().get().status == "sent"
    assert "ریسک" in api.last_text(APPLICANT_ID) and lender.name in api.last_text(APPLICANT_ID)
    deposit(opened, lender, 6 * M, jat(1405, 7, 11), superuser)  # a second deposit: no second message
    tick(api, None, hour=10)
    assert welcomes().count() == 1 and len(api.sent(APPLICANT_ID)) == 1


def test_not_for_drafts_reversed_deposits_or_borrowers(opened, lender, borrower, superuser):
    link(lender)
    agreement = Agreement.objects.create(person=lender, kind="deposit", principal=M)
    tx = Transaction.objects.create(
        fund_account=opened, kind="deposit", amount=M, occurred_at=jat(1405, 7, 10), person=lender, agreement=agreement
    )
    reminders.generate()
    assert not welcomes().exists()
    services.confirm(tx, superuser)
    services.reverse(tx, "typo", superuser)
    reminders.generate()
    assert not welcomes().exists()


def test_mute_and_custom_wording(opened, lender, superuser):
    lender.muted = True
    link(lender)
    deposit(opened, lender, 6 * M, jat(1405, 7, 10), superuser)
    MessageTemplate.objects.create(key=rules.LENDER_WELCOME, text="hello {name}")
    reminders.generate()
    assert not welcomes().exists()
    lender.muted = False
    lender.save()
    reminders.generate()
    assert welcomes().get().text == "hello Lender A"
