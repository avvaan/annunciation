from django.db import models
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.text import Truncator
from django_ckeditor_5.fields import CKEditor5Field

from .slugs import unique_slug


class NewsPostQuerySet(models.QuerySet):
    def published(self):
        """What visitors see: ticked *Опубликовано* and already due.

        `published_at` in the future holds a post back until then, so the
        secretary can prepare an announcement a week ahead.
        """
        return self.filter(is_published=True, published_at__lte=timezone.now())


class NewsPost(models.Model):
    title = models.CharField("Заголовок", max_length=300)
    slug = models.SlugField(
        "Адрес страницы", max_length=300, unique=True, blank=True,
        help_text="Латиницей, через дефис. Пусто — соберётся из заголовка.",
    )
    summary = models.TextField(
        "Кратко", blank=True,
        help_text="Одна-две фразы для списка новостей и для предпросмотра "
                  "ссылки в мессенджере. Пусто — возьмётся начало текста.",
    )
    content = CKEditor5Field("Текст", config_name="default")
    image = models.ImageField(
        "Изображение", upload_to="news/", blank=True, null=True,
        help_text="Необязательно. Горизонтальное фото, не уже 1200 px.",
    )
    author = models.CharField(
        "Подпись", max_length=200, blank=True,
        help_text="Кто пишет: «о. Иоанн», «Сестричество». Можно оставить пустым.",
    )
    is_published = models.BooleanField("Опубликовано", default=True)
    published_at = models.DateTimeField(
        "Дата публикации", default=timezone.now,
        help_text="Новость появится на сайте не раньше этого времени.",
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    updated_at = models.DateTimeField("Изменено", auto_now=True)

    objects = NewsPostQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at", "-created_at"]
        verbose_name = "Новость"
        verbose_name_plural = "Новости"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            source = getattr(self, "title_ru", None) or self.title
            self.slug = unique_slug(self, source, max_length=300, fallback="news")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("news:detail", kwargs={"slug": self.slug})

    @property
    def excerpt(self):
        """The summary, or the opening of the text with the markup taken out."""
        if self.summary:
            return self.summary
        return Truncator(strip_tags(self.content or "")).words(40, truncate=" …")

    @property
    def is_live(self):
        return self.is_published and self.published_at <= timezone.now()
