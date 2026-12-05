"""What the phone app leaves on the server: a push address per phone, and the
notices the office sends to those phones.

No account, no name, no address — a device row is an Expo push token, the
language the phone reads and the three kinds of notice it asked for. Deleting
the app (or switching notices off) is reported back by Expo, and the row is
switched off on the next send.
"""
from django.db import models


class Device(models.Model):
    PLATFORM_IOS = "ios"
    PLATFORM_ANDROID = "android"
    PLATFORM_CHOICES = [(PLATFORM_IOS, "iPhone"), (PLATFORM_ANDROID, "Android")]
    LANG_CHOICES = [("ru", "Русский"), ("en", "English")]

    token = models.CharField("Адрес для уведомлений (Expo)", max_length=200, unique=True)
    platform = models.CharField("Телефон", max_length=10, choices=PLATFORM_CHOICES,
                                default=PLATFORM_IOS)
    lang = models.CharField("Язык", max_length=2, choices=LANG_CHOICES, default="ru")
    announcements = models.BooleanField("Объявления", default=True,
                                        help_text="Объявления канцелярии.")
    services = models.BooleanField("Службы", default=True,
                                   help_text="Напоминания о богослужениях.")
    feasts = models.BooleanField("Праздники", default=True,
                                 help_text="Канун великих праздников.")
    is_active = models.BooleanField("Получает уведомления", default=True)
    last_error = models.CharField("Последняя ошибка", max_length=200, blank=True)
    created_at = models.DateTimeField("Подключён", auto_now_add=True)
    updated_at = models.DateTimeField("Изменён", auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "Телефон с приложением"
        verbose_name_plural = "Телефоны с приложением"

    def __str__(self):
        return f"{self.get_platform_display()} · {self.lang} · …{self.token[-10:]}"


class PushMessage(models.Model):
    TOPIC_ANNOUNCEMENTS = "announcements"
    TOPIC_SERVICES = "services"
    TOPIC_FEASTS = "feasts"
    TOPIC_CHOICES = [
        (TOPIC_ANNOUNCEMENTS, "Объявление"),
        (TOPIC_SERVICES, "Напоминание о службе"),
        (TOPIC_FEASTS, "Праздник"),
    ]

    topic = models.CharField("Тема", max_length=20, choices=TOPIC_CHOICES,
                             default=TOPIC_ANNOUNCEMENTS,
                             help_text="Уведомление получат телефоны, где эта тема включена.")
    # Russian is the source, as everywhere on the site; English is optional
    # and an English phone falls back to the Russian text.
    title_ru = models.CharField("Заголовок", max_length=120)
    body_ru = models.TextField("Текст", max_length=400, blank=True)
    title_en = models.CharField("Заголовок (English)", max_length=120, blank=True,
                                help_text="Пусто — английские телефоны получат русский текст.")
    body_en = models.TextField("Текст (English)", max_length=400, blank=True)
    announcement = models.ForeignKey(
        "core.Announcement", verbose_name="Объявление", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="push_messages",
        help_text="Нажатие на уведомление откроет это объявление в приложении.",
    )
    # A machine-made notice (the eve of a feast) carries a key, so the daily
    # command never sends the same one twice.
    dedupe_key = models.CharField("Ключ", max_length=100, blank=True, db_index=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    sent_at = models.DateTimeField("Отправлено", null=True, blank=True)
    sent_count = models.PositiveIntegerField("Доставлено", default=0)
    failed_count = models.PositiveIntegerField("Не доставлено", default=0)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Push-уведомление"
        verbose_name_plural = "Push-уведомления"

    def __str__(self):
        return self.title_ru

    def text_for(self, lang):
        """(title, body) in the phone's language; Russian when English is blank."""
        if lang == "en" and self.title_en:
            return self.title_en, self.body_en
        return self.title_ru, self.body_ru
