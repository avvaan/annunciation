"""Remind each Sunday's Coffee Hour team by e-mail. Run daily from cron.

Every scheduled Sunday is reminded at each offset (days before) once: the
offsets already sent are kept on the entry (``reminders_sent``), so the
command can run as often as you like. A missed day catches up — an entry
three days away that was never reminded gets the 3-day letter tomorrow
instead of nothing.
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from ministries.models import Ministry, MinistryScheduleEntry
from ministries.notify import coffee_entry_recipients, send_coffee_hour_reminder, site_url


def pending_offsets(days_until, offsets, already_sent):
    """The offsets due for an entry this many days away and not sent yet."""
    return [o for o in offsets if o not in already_sent and days_until <= o]


class Command(BaseCommand):
    help = "Рассылает дежурным трапезы напоминания о ближайшем воскресенье. Запускать раз в день; повторный запуск ничего не дублирует."

    def add_arguments(self, parser):
        parser.add_argument("--offsets", default="3,1",
                            help="За сколько дней напоминать, через запятую (по умолчанию 3,1).")
        parser.add_argument("--dry-run", action="store_true", help="Показать, кому ушли бы письма, ничего не отправляя.")
        parser.add_argument("--site-url", default="", help="Адрес сайта для ссылки в письме (иначе SITE_URL).")

    def handle(self, *args, **opts):
        today = timezone.localdate()
        base = (opts["site_url"] or site_url()).rstrip("/")
        try:
            offsets = sorted({int(x) for x in opts["offsets"].split(",") if x.strip()}, reverse=True)
        except ValueError:
            self.stderr.write("--offsets: нужны целые числа через запятую, например 3,1.")
            return
        if not offsets:
            self.stderr.write("--offsets: не указано ни одного дня.")
            return
        dry = opts["dry_run"]
        coffee_ids = [m.pk for m in Ministry.objects.filter(is_active=True) if m.is_coffee_hour]
        entries = (MinistryScheduleEntry.objects.select_related("ministry")
                   .filter(ministry_id__in=coffee_ids, date__gte=today).order_by("date"))
        sent = 0
        for entry in entries:
            days = (entry.date - today).days
            already = list(entry.reminders_sent or [])
            due = pending_offsets(days, offsets, already)
            if not due:
                continue
            recipients = coffee_entry_recipients(entry)
            self.stdout.write(f"{entry.ministry.name}: {entry.date:%d.%m.%Y} (через {days} дн.) — адресатов: {len(recipients)}")
            if dry:
                continue
            if recipients and send_coffee_hour_reminder(entry, recipients, base=base):
                sent += 1
            entry.reminders_sent = sorted(set(already) | set(due))
            entry.save(update_fields=["reminders_sent"])
        prefix = "[пробный прогон] " if dry else ""
        self.stdout.write(self.style.SUCCESS(f"{prefix}Готово. Отправлено писем: {sent}."))
