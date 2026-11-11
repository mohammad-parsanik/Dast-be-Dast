"""Queue the reminders that are due today and deliver the outbox (PLAN §5.5). Safe to run repeatedly."""

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand

from dastbedast.bot import outbox
from dastbedast.bot.bale import BaleClient
from dastbedast.fund import reminders


class Command(BaseCommand):
    help = "Queue due reminders and send everything waiting in the outbox."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--digest", action="store_true", help="Also queue today's admin digest (once a day).")
        parser.add_argument("--queue-only", action="store_true", help="Queue but do not send anything.")

    def handle(self, *args: Any, **options: Any) -> None:
        queued = reminders.generate()
        if options["digest"]:
            queued += outbox.queue_digest()
        self.stdout.write(f"{queued} reminder(s) queued")
        if options["queue_only"]:
            return
        sent, failed = outbox.deliver(BaleClient(settings.BALE_BOT_TOKEN), outbox.safir_from_settings())
        self.stdout.write(f"{sent} sent, {failed} not sent")
