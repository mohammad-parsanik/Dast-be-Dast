"""Deliver queued reminders (PLAN §5.5): through the bot when the person started it, else through Safir."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from dastbedast.fund.models import Reminder

from . import digest, ui
from .bale import BaleError, BotApi
from .models import BotAdmin
from .safir import PhoneSender, SafirClient, SafirError

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_WINDOW = timedelta(days=1)  # a reminder that could not be sent within a day is stale: leave it failed
S = Reminder.Status


def safir_from_settings() -> SafirClient | None:
    if not (settings.SAFIR_API_KEY and settings.SAFIR_BOT_ID):
        return None
    return SafirClient(settings.SAFIR_API_KEY, settings.SAFIR_BOT_ID, settings.SAFIR_BASE_URL)


def queue_digest() -> bool:
    """Queue today's admin digest once."""
    key = f"digest:{timezone.localdate().isoformat()}"
    if Reminder.objects.filter(key=key).exists():
        return False
    Reminder.objects.create(key=key, template="digest", text=digest.build(), channel=Reminder.Channel.ADMINS)
    return True


def _to_admins(api: BotApi, text: str) -> str:
    """Returns an error code, or '' when at least one admin got the message."""
    error = "no admins"
    for admin in BotAdmin.objects.filter(is_active=True, receives_digest=True, user__is_active=True):
        try:
            ui.send(api, admin.bale_user_id, text)
            error = ""
        except BaleError as exc:
            error = error and f"bot {exc.code}"
    return error


def send_one(reminder: Reminder, api: BotApi, safir: PhoneSender | None) -> None:
    person = reminder.person
    channel, error, routed = reminder.channel, "", True
    if reminder.channel == Reminder.Channel.ADMINS:
        error = _to_admins(api, reminder.text)
    else:
        routed = False
        error = "no channel"
        if person is not None and person.bale_user_id:
            routed = True
            try:
                ui.send(api, person.bale_user_id, reminder.text)
                channel, error = Reminder.Channel.BOT, ""
            except BaleError as exc:
                error = f"bot {exc.code}"
        if error and person is not None and person.phone and safir is not None:
            routed = True
            try:
                safir.send(person.phone, reminder.text)
                channel, error = Reminder.Channel.SAFIR, ""
            except SafirError as exc:
                error = f"safir {exc.code}"
    reminder.attempts += 1
    reminder.channel = channel
    reminder.error = error
    if not error:
        reminder.status, reminder.sent_at = S.SENT, timezone.now()
    else:
        reminder.status = S.FAILED if routed else S.SKIPPED
    reminder.save()


def deliver(api: BotApi, safir: PhoneSender | None) -> tuple[int, int]:
    """Send everything queued, and retry recent failures. Returns (sent, not sent)."""
    recent = timezone.now() - RETRY_WINDOW
    pending = Reminder.objects.filter(
        Q(status=S.QUEUED) | Q(status=S.FAILED, attempts__lt=MAX_ATTEMPTS, created_at__gte=recent)
    ).select_related("person")
    sent = failed = 0
    for reminder in pending.order_by("created_at"):
        send_one(reminder, api, safir)
        if reminder.status == S.SENT:
            sent += 1
        else:
            failed += 1
            log.warning("reminder %s not sent: %s", reminder.pk, reminder.error)
    return sent, failed
