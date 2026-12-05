from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from council.email_utils import send_meeting_reminder, send_task_reminder, site_url
from council.models import GROUP_COUNCIL, ActionItem, Meeting


def _pending_offsets(days_until, offsets, already_sent):
    """Offsets that are now due and not yet sent."""
    return [o for o in offsets if o not in already_sent and days_until <= o]


class Command(BaseCommand):
    help = (
        "Разослать совету напоминания о ближайших заседаниях и сроках поручений. "
        "Запускается раз в день (cron). Повторный запуск ничего не дублирует."
    )

    def add_arguments(self, parser):
        parser.add_argument("--meeting-offsets", default="7,1",
                            help="За сколько дней напоминать о заседании (через запятую).")
        parser.add_argument("--task-offsets", default="3,0",
                            help="За сколько дней напоминать о сроке поручения (через запятую).")
        parser.add_argument("--dry-run", action="store_true",
                            help="Показать, что ушло бы, ничего не отправляя.")

    def handle(self, *args, **opts):
        today = timezone.localdate()
        base = site_url()
        m_offsets = sorted((int(x) for x in opts["meeting_offsets"].split(",") if x.strip()), reverse=True)
        t_offsets = sorted((int(x) for x in opts["task_offsets"].split(",") if x.strip()), reverse=True)
        dry = opts["dry_run"]

        council = list(
            get_user_model().objects.filter(groups__name=GROUP_COUNCIL, is_active=True)
            .exclude(email="").distinct()
        )
        sent = 0

        for m in Meeting.objects.filter(status=Meeting.Status.PLANNED, date__gte=today):
            days = (m.date - today).days
            pending = _pending_offsets(days, m_offsets, m.reminders_sent or [])
            if not pending:
                continue
            self.stdout.write(f"Заседание «{m.title}» ({m.date}, через {days} дн.) → {len(council)} чел.")
            if not dry:
                for u in council:
                    send_meeting_reminder(m, u, days, base=base)
                    sent += 1
                m.reminders_sent = sorted(set((m.reminders_sent or []) + pending))
                m.save(update_fields=["reminders_sent"])

        items = ActionItem.objects.filter(
            status=ActionItem.Status.OPEN, due_date__isnull=False, assignee__isnull=False,
        ).select_related("assignee")
        for item in items:
            if not item.assignee.email:
                continue
            days = (item.due_date - today).days
            pending = _pending_offsets(days, t_offsets, item.reminders_sent or [])
            if not pending:
                continue
            self.stdout.write(f"Поручение «{item.title}» (срок {item.due_date}, через {days} дн.) → {item.assignee.email}")
            if not dry:
                send_task_reminder(item, item.assignee, days, base=base)
                sent += 1
                item.reminders_sent = sorted(set((item.reminders_sent or []) + pending))
                item.save(update_fields=["reminders_sent"])

        self.stdout.write(self.style.SUCCESS(
            f"{'[проба] ' if dry else ''}Готово. Писем отправлено: {sent}. "
            f"Получателей в совете: {len(council)}."
        ))
