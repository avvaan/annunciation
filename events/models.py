from django.db import models
from django.db.models import Q
from django.utils import timezone
from django_ckeditor_5.fields import CKEditor5Field


class EventQuerySet(models.QuerySet):
    def public(self):
        """What the public events page may show.

        Ticked *Показывать на сайте*, and not the event of a Closed or retired
        ministry: a Closed ministry's content is members-only by the parish's
        own decision, and an event its leader adds in the portal must not
        quietly undo that on the public site. (The ministry's own portal page
        reads `ministry.events` directly and still shows it to members.)
        """
        return (
            self.filter(is_active=True)
            .exclude(ministry__is_private=True)
            .exclude(ministry__is_active=False)
        )

    def upcoming(self, today=None):
        today = today or timezone.localdate()
        return self.public().filter(date__gte=today).order_by("date", "time")

    def past(self, today=None):
        today = today or timezone.localdate()
        return self.public().filter(date__lt=today).order_by("-date", "-time")


class Event(models.Model):
    """A parish event that is not a service: a feast-day meal, a pilgrimage,
    a talk, a working bee. Services live in the `services` app's schedule."""

    title = models.CharField("Название", max_length=300)
    description = CKEditor5Field("Описание", config_name="default", blank=True)
    date = models.DateField("Дата")
    time = models.TimeField("Начало", blank=True, null=True)
    end_time = models.TimeField("Окончание", blank=True, null=True)
    location = models.CharField(
        "Место", max_length=300, blank=True,
        help_text="Пусто — значит, в храме.",
    )
    link_url = models.URLField("Ссылка", blank=True, null=True,
                               help_text="Регистрация, подробности, трансляция.")
    link_text = models.CharField("Текст ссылки", max_length=100, blank=True)
    image = models.ImageField("Изображение", upload_to="events/", blank=True, null=True)
    ministry = models.ForeignKey(
        "ministries.Ministry", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="events", verbose_name="Служение",
        help_text="Если указано, событие принадлежит служению и показывается "
                  "на его странице в портале.",
    )
    is_active = models.BooleanField("Показывать на сайте", default=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    objects = EventQuerySet.as_manager()

    class Meta:
        ordering = ["date", "time"]
        verbose_name = "Событие"
        verbose_name_plural = "События"

    def __str__(self):
        return f"{self.title} — {self.date:%d.%m.%Y}"
