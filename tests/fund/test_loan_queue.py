"""Manual ordering of the loan approval queue (PLAN §5.1)."""

import re

import pytest
from django.urls import reverse

from dastbedast.fund import services
from dastbedast.fund.models import LoanRequest

from .conftest import M


@pytest.fixture
def requests(borrower):
    return [LoanRequest.objects.create(person=borrower, requested_amount=i * M, purpose="rent") for i in range(1, 5)]


def order():
    return [r.requested_amount // M for r in services.loan_queue()]


def test_arrival_order_until_someone_moves_a_request(requests, operator, borrower):
    a, _, c, d = requests
    assert order() == [1, 2, 3, 4]
    assert services.move_requests([c], "up", operator)
    assert order() == [1, 3, 2, 4]
    assert services.move_requests([d], "first", operator) and order() == [4, 1, 3, 2]
    assert services.move_requests([a], "down", operator) and order() == [4, 3, 1, 2]
    assert services.move_requests([d], "last", operator) and order() == [3, 1, 2, 4]
    assert not services.move_requests([d], "down", operator) and not services.move_requests([c], "up", operator)
    LoanRequest.objects.create(person=borrower, requested_amount=5 * M, purpose="rent")
    assert order() == [3, 1, 2, 4, 5]  # newcomers go to the end
    d.refresh_from_db()
    assert d.history.first().history_user == operator


def test_decided_requests_leave_the_queue(requests, operator):
    services.reject_request(requests[1])
    assert order() == [1, 3, 4]
    with pytest.raises(services.ServiceError):
        services.move_requests([requests[1]], "up", operator)
    services.move_requests([requests[2]], "up", operator)
    assert order() == [3, 1, 4]


def test_admin_list_follows_the_queue_and_moves_a_selection(client, requests, operator):
    client.force_login(operator)
    url = reverse("admin:fund_loanrequest_changelist")
    services.reject_request(requests[0])

    def listed():
        page = client.get(url).content.decode()
        pks = re.findall(r'name="_selected_action" value="(\d+)"', page)
        return [LoanRequest.objects.get(pk=pk).requested_amount // M for pk in pks]

    def act(action, *picked):
        client.post(url, {"action": action, "_selected_action": [requests[i - 1].pk for i in picked]})

    assert listed() == [2, 3, 4, 1]  # the rejected one after the queue
    act("move_first", 3, 4)
    assert listed() == [3, 4, 2, 1]
    act("move_up", 3, 4)  # already at the top: they do not swap
    assert listed() == [3, 4, 2, 1]
    act("move_down", 3, 4)
    assert listed() == [2, 3, 4, 1]
    act("move_last", 2)
    act("move_up", 4)
    assert listed() == [4, 3, 2, 1]
    act("move_up", 1)  # not in the queue: nothing changes
    assert listed() == [4, 3, 2, 1]
