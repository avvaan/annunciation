import calendar
import datetime

from django.core.management.base import BaseCommand
from django.utils import timezone

from council.models import Meeting


def second_sunday(year, month):
    sundays = [
        d for d in calendar.Calendar().itermonthdates(year, month)
        if d.month == month and d.weekday() == 6
    ]
    return sundays[1]


def _year_ahead(today):
    """The last day of the month twelve months from now."""
    y, m = today.year + 1, today.month
    return datetime.date(y, m, calendar.monthrange(y, m)[1])


class Command(BaseCommand):
    help = (
        "Назначить заседания совета на второе воскресенье каждого месяца, "
        "с сегодняшнего дня до указанной даты (по умолчанию — на год вперёд). "
        "Даты, на которые заседание уже есть, пропускаются."
    )

    DEFAULT_AGENDA = (
        "1. Молитва\n"
        "2. Утверждение протокола прошлого заседания\n"
        "3. Финансовый отчёт\n"
        "4. Отчёты комиссий и служений\n"
        "5. Текущие дела\n"
        "6. Новые вопросы\n"
        "7. Молитва"
    )

    def add_arguments(self, parser):
        parser.add_argument("--through", default="",
                            help="Последняя дата (ГГГГ-ММ-ДД). По умолчанию — год вперёд.")
        parser.add_argument("--title", default="Заседание приходского совета",
                            help="Название заседания.")
        parser.add_argument("--time", default="12:00",
                            help="Время ЧЧ:ММ или «none» без времени.")
        parser.add_argument("--location", default="", help="Место.")
        parser.add_argument("--no-agenda", action="store_true",
                            help="Не заполнять повестку по умолчанию.")

    def handle(self, *args, **opts):
        today = timezone.localdate()
        end = datetime.date.fromisoformat(opts["through"]) if opts["through"] else _year_ahead(today)
        time = None if opts["time"].lower() == "none" else datetime.time.fromisoformat(opts["time"])
        agenda = "" if opts["no_agenda"] else self.DEFAULT_AGENDA

        created, skipped = 0, 0
        y, m = today.year, today.month
        while datetime.date(y, m, 1) <= end:
            d = second_sunday(y, m)
            if today <= d <= end:
                if Meeting.objects.filter(date=d).exists():
                    skipped += 1
                else:
                    Meeting.objects.create(
                        title=opts["title"], date=d, time=time,
                        location=opts["location"], agenda=agenda,
                        status=Meeting.Status.PLANNED,
                    )
                    created += 1
                    self.stdout.write(f"  + {d:%d.%m.%Y}")
            m += 1
            if m > 12:
                m, y = 1, y + 1

        self.stdout.write(self.style.SUCCESS(
            f"Готово: создано {created}, пропущено {skipped} (уже были)."
        ))
