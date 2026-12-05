from django.db import models
from django.urls import reverse
from django.utils import timezone


class PublishedPostQuerySet(models.QuerySet):
    def published(self):
        """What the public sees: published, and not dated in the future —
        a post sent ahead of time (Sunday's sermon on Saturday night) waits
        for its date instead of appearing at once."""
        return self.filter(is_published=True, published_at__lte=timezone.now())

    def sermons(self):
        return self.filter(category=BlogPost.CATEGORY_SERMON)

    def posts(self):
        return self.exclude(category=BlogPost.CATEGORY_SERMON)


class BlogPost(models.Model):
    # How html_content is rendered. Campaign mailings are shown as email HTML
    # inside an iframe (they are whole e-mail documents with their own
    # layout); posts written in the admin or published through the publish
    # API are plain article HTML rendered straight into the site layout.
    FORMAT_EMAIL = "email"
    FORMAT_ARTICLE = "article"
    FORMAT_CHOICES = [
        (FORMAT_ARTICLE, "Статья (в оформлении сайта)"),
        (FORMAT_EMAIL, "Письмо рассылки (показывается во фрейме)"),
    ]

    # Sermons get their own page (/sermons/) and stay out of the blog list,
    # so the Sunday sermon does not drown among the other posts.
    CATEGORY_POST = "post"
    CATEGORY_SERMON = "sermon"
    CATEGORY_CHOICES = [
        (CATEGORY_POST, "Запись блога"),
        (CATEGORY_SERMON, "Проповедь"),
    ]

    campaign = models.OneToOneField(
        "newsletter.EmailCampaign",
        verbose_name="Рассылка",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="blog_post",
        help_text="Заполняется само, если запись сделана из отправленной рассылки.",
    )
    title = models.CharField("Заголовок", max_length=200)
    slug = models.SlugField(
        "Адрес (slug)", max_length=220, unique=True,
        help_text="Латиницей, через дефис: часть адреса страницы.",
    )
    excerpt = models.TextField(
        "Краткое содержание", blank=True,
        help_text="Две-три строки для списка записей.",
    )
    # Email HTML (iframe) or article HTML, see body_format.
    html_content = models.TextField("Текст (HTML)")
    body_format = models.CharField(
        "Оформление", max_length=10, choices=FORMAT_CHOICES, default=FORMAT_ARTICLE,
    )
    category = models.CharField(
        "Раздел", max_length=10, choices=CATEGORY_CHOICES,
        default=CATEGORY_POST, db_index=True,
    )
    # The featured image is stored on the site (MEDIA_ROOT): uploaded in the
    # admin, or downloaded by the publish API from image_url. When a download
    # fails the API links the remote picture in featured_image_url instead.
    featured_image = models.ImageField(
        "Изображение", upload_to="blog/featured/", blank=True,
    )
    featured_image_url = models.URLField(
        "…или внешний адрес изображения", max_length=500, blank=True,
        help_text="Используется, только если файл выше не загружен.",
    )
    # Where the featured image was fetched from (e.g. a Wikimedia Commons
    # URL) — lets a re-publish skip downloading the same image again.
    featured_image_source_url = models.URLField(
        "Источник изображения", max_length=500, blank=True,
        help_text="Откуда изображение скачано при публикации через API.",
    )
    image_credit = models.TextField(
        "Подпись к изображению", blank=True,
        help_text="Автор и источник, показываются под изображением. "
                  "Можно простой HTML: ссылки, курсив.",
    )
    published_at = models.DateTimeField(
        "Дата публикации", default=timezone.now,
        help_text="Запись появится на сайте не раньше этого времени.",
    )
    is_published = models.BooleanField("Опубликовано", default=True)
    created_at = models.DateTimeField("Создано", auto_now_add=True)

    objects = PublishedPostQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at"]
        verbose_name = "Запись блога"
        verbose_name_plural = "Блог и проповеди"

    def __str__(self):
        return self.title

    @property
    def is_article(self):
        return self.body_format == self.FORMAT_ARTICLE

    @property
    def is_sermon(self):
        return self.category == self.CATEGORY_SERMON

    @property
    def image_src(self):
        """The picture to show: the stored file, else the linked one."""
        if self.featured_image:
            return self.featured_image.url
        return self.featured_image_url

    @property
    def is_live(self):
        return self.is_published and self.published_at <= timezone.now()

    def get_absolute_url(self):
        name = "sermons:post" if self.is_sermon else "blog:post"
        return reverse(name, kwargs={"slug": self.slug})
