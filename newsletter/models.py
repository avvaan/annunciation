import uuid

from django.db import models


class Subscriber(models.Model):
    """Newsletter sign-up with double opt-in (confirm) and one-click unsubscribe."""

    email = models.EmailField(unique=True)
    name = models.CharField(max_length=200, blank=True)
    subscribed_at = models.DateTimeField(auto_now_add=True)
    is_active = models.BooleanField(default=False, help_text="Подтверждён по e-mail")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmation_token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    unsubscribe_token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    class Meta:
        ordering = ["-subscribed_at"]
        verbose_name = "Подписчик"
        verbose_name_plural = "Подписчики рассылки"

    def __str__(self):
        return self.email


class EmailCampaign(models.Model):
    """One mailing to every confirmed subscriber, written in the admin (or
    drafted by AI, or posted through the campaign API) and sent once."""

    STATUS_DRAFT = "draft"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_CHOICES = [
        (STATUS_DRAFT, "Черновик"),
        (STATUS_SENDING, "Отправляется…"),
        (STATUS_SENT, "Отправлена"),
    ]

    title = models.CharField(
        "Название", max_length=200,
        help_text="Для себя — получатели его не видят.",
    )
    subject = models.CharField("Тема письма", max_length=200)
    preheader = models.CharField(
        "Анонс", max_length=200, blank=True,
        help_text="Строка, которую почтовые программы показывают сразу после темы.",
    )
    html_content = models.TextField("HTML письма", blank=True)
    publish_to_blog = models.BooleanField(
        "Опубликовать в блоге после отправки", default=True,
        help_text="Отправленное письмо появится записью в блоге прихода.",
    )

    status = models.CharField(
        "Состояние", max_length=20, choices=STATUS_CHOICES, default=STATUS_DRAFT,
    )
    created_at = models.DateTimeField("Создана", auto_now_add=True)
    updated_at = models.DateTimeField("Изменена", auto_now=True)
    sent_at = models.DateTimeField("Отправлена", null=True, blank=True)
    total_sent = models.PositiveIntegerField("Доставлено", default=0)
    total_failed = models.PositiveIntegerField("Ошибок", default=0)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Рассылка"
        verbose_name_plural = "Рассылки"

    def __str__(self):
        return f"{self.title} [{self.get_status_display()}]"


class CampaignSend(models.Model):
    """One recipient of one campaign. The row is written before the message
    goes out, so a retried send skips everyone already processed."""

    campaign = models.ForeignKey(
        EmailCampaign, on_delete=models.CASCADE, related_name="sends",
        verbose_name="Рассылка",
    )
    subscriber = models.ForeignKey(
        Subscriber, on_delete=models.SET_NULL, null=True, blank=True,
        verbose_name="Подписчик",
    )
    email = models.EmailField("E-mail")
    sent_at = models.DateTimeField("Время", auto_now_add=True)
    success = models.BooleanField("Доставлено", default=True)
    error = models.TextField("Ошибка", blank=True)

    class Meta:
        ordering = ["-sent_at"]
        verbose_name = "Отправка письма"
        verbose_name_plural = "Отправки писем"
        constraints = [
            models.UniqueConstraint(fields=["campaign", "email"], name="newsletter_send_once_per_email"),
        ]

    def __str__(self):
        return f"{'+' if self.success else '-'} {self.email}"
