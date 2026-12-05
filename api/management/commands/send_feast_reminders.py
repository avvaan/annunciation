"""Канун великого праздника — уведомление на телефоны, где оно включено.

Запускается раз в день после обеда (cron на сервере):

    python manage.py send_feast_reminders

Смотрит на завтрашний день: если завтра один из великих праздников из
``chat.church_calendar`` (по старому стилю, с престольным праздником прихода),
отправляет одно уведомление, по-русски и по-английски, и запоминает его, так
что второй запуск в тот же день ничего не отправит.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from api import push
from api.models import PushMessage


class Command(BaseCommand):
    help = "Отправить уведомление накануне великого праздника, если завтра праздник."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="Только сказать, что было бы отправлено.")

    def handle(self, *args, **options):
        from chat.church_calendar import feast_on

        tomorrow = timezone.localdate() + timedelta(days=1)
        feast = feast_on(tomorrow)
        if not feast:
            self.stdout.write(f"{tomorrow}: великого праздника нет.")
            return

        key = f"feast:{tomorrow.isoformat()}"
        if PushMessage.objects.filter(dedupe_key=key, sent_at__isnull=False).exists():
            self.stdout.write(f"{tomorrow}: уже отправлено.")
            return

        if options["dry_run"]:
            self.stdout.write(f"Было бы отправлено: Завтра — {feast['name_ru']} / "
                              f"Tomorrow — {feast['name_en']}")
            return

        message, _ = PushMessage.objects.get_or_create(dedupe_key=key, defaults={
            "topic": PushMessage.TOPIC_FEASTS,
            "title_ru": f"Завтра: {feast['name_ru']}"[:120],
            "body_ru": "Расписание богослужений — в приложении.",
            "title_en": f"Tomorrow: {feast['name_en']}"[:120],
            "body_en": "See the services in the app.",
        })
        sent, failed = push.send(message)
        self.stdout.write(f"{feast['name_ru']}: доставлено {sent}, не доставлено {failed}.")
