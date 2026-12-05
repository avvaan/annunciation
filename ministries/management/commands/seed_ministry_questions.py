"""Open each ministry's discussion with a pinned question to its members.

Idempotent: a ministry that already has the topic is skipped.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from ministries.models import Ministry, MinistryTopic

TITLE = "Что вы хотели бы видеть на странице служения?"

BODY = (
    "Это рабочая страница нашего служения в портале прихода. Расскажите, что "
    "было бы полезно здесь держать: график, документы и памятки, фотографии, "
    "отчёты, списки, просьбы о помощи — или что-то своё. Напишите ответ ниже: "
    "его увидят все участники служения."
)


class Command(BaseCommand):
    help = "Создаёт в каждом служении закреплённую тему с вопросом к участникам. Повторный запуск ничего не дублирует."

    def add_arguments(self, parser):
        parser.add_argument("--author", default="",
                            help="Логин автора темы. По умолчанию — первый суперпользователь.")

    def handle(self, *args, **opts):
        User = get_user_model()
        if opts["author"]:
            author = User.objects.filter(username=opts["author"]).first()
            if author is None:
                self.stderr.write(f"Пользователя «{opts['author']}» нет.")
                return
        else:
            author = User.objects.filter(is_superuser=True).order_by("pk").first()

        created = skipped = 0
        for ministry in Ministry.objects.filter(is_active=True):
            _topic, was_created = MinistryTopic.objects.get_or_create(
                ministry=ministry, title=TITLE,
                defaults={"body": BODY, "author": author, "is_pinned": True},
            )
            if was_created:
                created += 1
                self.stdout.write(f"  + {ministry.name}")
            else:
                skipped += 1
        self.stdout.write(self.style.SUCCESS(
            f"Готово. Создано тем: {created}, уже были: {skipped}. Автор: {author or '—'}."))
