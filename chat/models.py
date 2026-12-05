"""The parish chat bot's stored state.

* ``ChatSettings`` — a singleton the office edits in the admin (turn the bot
  off, add facts the site does not state, cap how much one visitor may ask).
* ``Conversation`` — one visitor's thread. Signed-in visitors are tracked by
  ``user``; everyone else by their Django session key, so nobody needs an
  account to ask a question.
* ``Message`` — one bubble, from the visitor or from the bot.
* ``PhotoSubmission`` — a photo sent through the chat for the gallery, and
  what the bot decided about it.

Nothing here is private parish data: the bot answers from the public site, and
a thread holds only what the visitor typed and what the bot said back.

The gallery is a separate app that may not be installed yet, so nothing here
has a foreign key into it: the album is named by title and the photo by its
id. A migration of this app must never depend on an app that may be absent.
"""
from django.conf import settings as django_settings
from django.db import models

DEFAULT_PHOTO_ALBUM_TITLE = "От наших прихожан"
DEFAULT_PHOTO_ALBUM_TITLE_EN = "From our parishioners"


class ChatSettings(models.Model):
    """Singleton (pk=1) with the live controls of the chat bot.

    Lets the office turn the bot on and off, add what the site does not say
    and cap its usage without touching the server. Read it with
    ``ChatSettings.load()``.
    """

    enabled = models.BooleanField(
        "Чат включён",
        default=True,
        help_text=(
            "Когда включено, плавающий чат на страницах сайта отвечает "
            "посетителям сам. Выключите — и чат исчезнет с сайта. "
            "(Нужен ещё ключ ANTHROPIC_API_KEY на сервере.)"
        ),
    )
    persona = models.TextField(
        "Свой голос и стиль",
        blank=True,
        help_text=(
            "Необязательно. Оставьте пустым — бот пишет встроенным голосом. "
            "Если заполнить, этот текст заменит указания о тоне и длине "
            "ответов. Сведения о приходе и правила безопасности добавляются "
            "всегда, что бы здесь ни было написано."
        ),
    )
    extra_knowledge = models.TextField(
        "Что ещё боту нужно знать",
        blank=True,
        help_text=(
            "То, чего нет на сайте: перенос службы, к кому обращаться по "
            "поводу крещения, где парковаться. Простым текстом, по одному "
            "факту в строке. Добавляется к каждому ответу и важнее того, что "
            "написано на сайте."
        ),
    )
    photo_uploads_enabled = models.BooleanField(
        "Принимать фотографии для галереи",
        default=True,
        help_text=(
            "Посетитель может приложить фотографию в чате. Бот смотрит на неё "
            "и либо публикует в галерее, либо откладывает для вас, либо "
            "отклоняет. Любую опубликованную фотографию можно снять одной "
            "галочкой на странице фотографий. Работает, когда на сайте есть "
            "фотогалерея."
        ),
    )
    photo_album_title = models.CharField(
        "Альбом для фотографий из чата",
        max_length=200,
        blank=True,
        help_text=(
            "Название альбома галереи, куда попадают фотографии из чата. "
            "Пусто — альбом «От наших прихожан», он создаётся сам."
        ),
    )
    daily_photo_limit = models.PositiveIntegerField(
        "Фотографий от одного посетителя в сутки",
        default=5,
        help_text="Сколько фотографий один посетитель может прислать за 24 часа. 0 — без ограничения.",
    )
    daily_message_limit = models.PositiveIntegerField(
        "Вопросов от одного посетителя в сутки",
        default=40,
        help_text=(
            "Сколько вопросов один посетитель может задать за 24 часа, прежде "
            "чем бот попросит написать в приход. Держит расходы на ИИ "
            "предсказуемыми. 0 — без ограничения."
        ),
    )
    updated_at = models.DateTimeField("Изменено", auto_now=True)

    class Meta:
        verbose_name = "Настройки чата"
        verbose_name_plural = "Настройки чата"

    def __str__(self):
        return "Настройки чата"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce the singleton
        super().save(*args, **kwargs)

    @property
    def album_title(self):
        return (self.photo_album_title or "").strip() or DEFAULT_PHOTO_ALBUM_TITLE

    @classmethod
    def load(cls):
        """The single settings row, created with the defaults on first use."""
        obj, _created = cls.objects.get_or_create(pk=1)
        return obj


class Conversation(models.Model):
    """One visitor's chat thread."""

    user = models.ForeignKey(
        django_settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="chat_conversations",
        verbose_name="Пользователь",
        help_text="Если посетитель вошёл на сайт; для гостей пусто.",
    )
    session_key = models.CharField(
        "Ключ сессии", max_length=40, blank=True, db_index=True,
        help_text="Как узнаётся гость, не вошедший на сайт.",
    )
    language = models.CharField(
        "Язык страницы", max_length=10, blank=True,
        help_text="Язык сайта, на котором шёл разговор (ru / en).",
    )
    started_at = models.DateTimeField("Начат", auto_now_add=True)
    last_message_at = models.DateTimeField("Последнее сообщение", auto_now=True)

    class Meta:
        ordering = ["-last_message_at"]
        verbose_name = "Разговор в чате"
        verbose_name_plural = "Разговоры в чате"

    def __str__(self):
        who = self.user.get_username() if self.user_id else f"Гость {self.session_key[:8]}"
        return f"{who} — {self.started_at:%d.%m.%Y %H:%M}"


class Message(models.Model):
    ROLE_VISITOR = "visitor"
    ROLE_BOT = "bot"
    ROLE_CHOICES = [
        (ROLE_VISITOR, "Посетитель"),
        (ROLE_BOT, "Бот"),
    ]

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages",
        verbose_name="Разговор",
    )
    role = models.CharField("Кто", max_length=10, choices=ROLE_CHOICES)
    body = models.TextField("Текст")
    created_at = models.DateTimeField("Время", auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = "Сообщение чата"
        verbose_name_plural = "Сообщения чата"

    @property
    def from_bot(self):
        return self.role == self.ROLE_BOT

    def __str__(self):
        return f"[{self.created_at:%d.%m.%Y %H:%M}] {self.get_role_display()}: {self.body[:60]}"


class PhotoSubmission(models.Model):
    """One photograph sent through the chat, and what was decided about it.

    The row is kept whatever the verdict, so the office can see what comes
    in. The **file** is kept only when the photo was published or set aside
    for review — a declined image is not stored at all, because keeping it
    would mean keeping exactly the material that was refused.
    """

    VERDICT_PUBLISHED = "published"
    VERDICT_REFERRED = "referred"
    VERDICT_REJECTED = "rejected"
    VERDICT_CHOICES = [
        (VERDICT_PUBLISHED, "Опубликована в галерее"),
        (VERDICT_REFERRED, "Отложена — ждёт решения человека"),
        (VERDICT_REJECTED, "Отклонена"),
    ]

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="photo_submissions",
        verbose_name="Разговор",
    )
    # The gallery photo this became, when the file was kept. An id, not a
    # foreign key: the gallery app may not be installed (see the module note).
    photo_id = models.PositiveIntegerField(
        "Фото в галерее (номер)", null=True, blank=True,
    )
    verdict = models.CharField("Решение", max_length=20, choices=VERDICT_CHOICES)
    reason = models.CharField(
        "Что бот ответил", max_length=400, blank=True,
        help_text="Что бот сказал посетителю о своём решении.",
    )
    caption = models.CharField("Подпись", max_length=300, blank=True)
    note = models.CharField(
        "Что написал посетитель", max_length=500, blank=True,
    )
    created_at = models.DateTimeField("Прислана", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Фотография из чата"
        verbose_name_plural = "Фотографии из чата"

    def __str__(self):
        return f"[{self.created_at:%d.%m.%Y %H:%M}] {self.get_verdict_display()}"
