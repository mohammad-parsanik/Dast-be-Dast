"""§4.3(b): keep lending and snooze the surplus alert until a date."""

import pytest
from django.contrib.auth.models import Permission, User
from django.urls import reverse

from dastbedast.bot import digest
from dastbedast.fund import services
from dastbedast.fund.models import SurplusSnooze

from .conftest import M, jat
from .test_services import deposit

NAME = "Patient lender"


@pytest.fixture
def at(monkeypatch):
    def set_today(y, m, d):
        monkeypatch.setattr(services, "today", lambda: jat(y, m, d).date())

    return set_today


@pytest.fixture
def with_surplus(opened, lender, operator, at):
    lender.name = NAME
    lender.save()
    deposit(opened, lender, 5 * M, jat(1405, 7, 2), operator, subordinated=True)
    at(1405, 7, 20)


def shown(client):
    """Whether the dashboard and the digest name the lender in the alert. They must agree."""
    on_dashboard = NAME in client.get(reverse("fund_dashboard")).content.decode()
    assert (NAME in digest.build()) == on_dashboard
    return on_dashboard


def test_snooze_hides_the_alert_until_the_date(client, operator, with_surplus, at):
    client.force_login(operator)
    url = reverse("fund_surplus_snooze")
    assert shown(client)
    assert client.post(url, {"until": "1405/08/10"}).status_code == 302
    row = SurplusSnooze.objects.get()
    assert (row.until, row.created_by) == (jat(1405, 8, 10).date(), operator)
    assert not shown(client)
    assert "1405/08/10" in client.get(reverse("fund_dashboard")).content.decode()
    at(1405, 8, 9)
    assert not shown(client)
    at(1405, 8, 10)
    assert shown(client)


def test_snooze_can_be_ended_early_and_keeps_history(client, operator, with_surplus):
    client.force_login(operator)
    services.snooze_surplus(jat(1405, 8, 10).date(), operator)
    client.post(reverse("fund_surplus_snooze"), {"do": "end"})
    assert shown(client) and SurplusSnooze.objects.count() == 2
    assert client.get(reverse("admin:fund_surplussnooze_changelist")).status_code == 200
    assert client.get(reverse("admin:fund_surplussnooze_add")).status_code == 403


@pytest.mark.parametrize("until", ["1405/07/20", "1405/07/01", "soon", ""])
def test_bad_dates_are_refused(client, operator, with_surplus, until):
    client.force_login(operator)
    client.post(reverse("fund_surplus_snooze"), {"until": until})
    assert not SurplusSnooze.objects.exists() and shown(client)


def test_needs_permission_and_post(client, operator, with_surplus):
    assert operator.has_perm("fund.add_surplussnooze") and not operator.has_perm("fund.delete_surplussnooze")
    client.force_login(operator)
    assert client.get(reverse("fund_surplus_snooze")).status_code == 405
    viewer = User.objects.create_user("viewer", password="x", is_staff=True)
    viewer.user_permissions.add(Permission.objects.get(codename="view_transaction"))
    client.force_login(viewer)
    assert client.post(reverse("fund_surplus_snooze"), {"until": "1405/08/10"}).status_code == 403
    assert "snooze-until" not in client.get(reverse("fund_dashboard")).content.decode()
    assert not SurplusSnooze.objects.exists()
