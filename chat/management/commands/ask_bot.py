"""Ask the parish chat bot a question from the command line.

The quickest way to check, on the real server with the real key, that the bot
is wired up and answering — without opening a browser:

    python manage.py ask_bot "Когда литургия?"
    python manage.py ask_bot "When is the Liturgy?" --lang en
    python manage.py ask_bot "Как подать записку?" --show-prompt

Nothing is saved: the question is not stored as a conversation.
"""
from django.core.management.base import BaseCommand, CommandError
from django.utils import translation

from chat.ai import ChatBotError, build_system_prompt, generate_reply
from chat.models import ChatSettings


class _FakeMessage:
    """A Message-shaped object, so nothing has to be written to the database."""

    def __init__(self, role, body):
        self.role = role
        self.body = body


class Command(BaseCommand):
    help = "Задать вопрос чат-боту прихода и напечатать ответ."

    def add_arguments(self, parser):
        parser.add_argument("question", help="Вопрос боту.")
        parser.add_argument(
            "--lang", default="ru", choices=["ru", "en"],
            help="Язык страницы, на которой будто бы сидит посетитель (ru / en). По умолчанию ru.")
        parser.add_argument(
            "--show-prompt", action="store_true",
            help="Напечатать и собранный системный промпт.")

    def handle(self, *args, **options):
        cfg = ChatSettings.load()
        if not cfg.enabled:
            self.stdout.write(self.style.WARNING("Чат выключен в админке — спрашиваю всё равно."))

        lang = options["lang"]
        with translation.override(lang):
            if options["show_prompt"]:
                self.stdout.write(build_system_prompt(cfg.persona or None, cfg.extra_knowledge, lang))
                self.stdout.write("")
            try:
                reply = generate_reply(
                    [_FakeMessage("visitor", options["question"])],
                    persona=cfg.persona or None,
                    extra_knowledge=cfg.extra_knowledge,
                    page_language=lang,
                )
            except ChatBotError as e:
                raise CommandError(str(e))

        if not reply:
            raise CommandError("Бот не вернул текста.")
        self.stdout.write(self.style.SUCCESS(reply))
