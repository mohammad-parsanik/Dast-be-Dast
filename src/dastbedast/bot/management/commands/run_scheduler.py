"""The scheduler loop (PLAN §6): reminders, the outbox and the admins' daily digest.

Messages only go out between REMINDER_START_HOUR and REMINDER_END_HOUR (local time); anything queued
outside those hours waits for the morning.
"""

import logging
import time
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from dastbedast.bot import outbox
from dastbedast.bot.bale import BaleClient, BotApi
from dastbedast.bot.safir import PhoneSender
from dastbedast.fund import reminders

log = logging.getLogger("dastbedast.scheduler")


def tick(api: BotApi, safir: PhoneSender | None, hour: int) -> tuple[int, int] | None:
    """One pass. Returns ``None`` outside sending hours."""
    if not settings.REMINDER_START_HOUR <= hour < settings.REMINDER_END_HOUR:
        return None
    reminders.generate()
    outbox.queue_digest()
    return outbox.deliver(api, safir)


class Command(BaseCommand):
    help = "Run the reminder scheduler loop."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--once", action="store_true", help="Run one pass and exit.")

    def handle(self, *args: Any, **options: Any) -> None:
        api = BaleClient(settings.BALE_BOT_TOKEN)
        safir = outbox.safir_from_settings()
        log.info("scheduler started (safir %s)", "on" if safir else "off")
        while True:
            try:
                result = tick(api, safir, timezone.localtime().hour)
                if result and any(result):
                    log.info("reminders: %d sent, %d not sent", *result)
            except Exception as exc:  # keep the loop alive; messages can carry PII, so log the type only
                log.error("scheduler pass failed: %s", type(exc).__name__)
            if options["once"]:
                return
            time.sleep(settings.SCHEDULER_INTERVAL_SECONDS)
