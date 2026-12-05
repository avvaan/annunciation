from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count, OuterRef, Q, Subquery
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from news.slugs import unique_slug

from .storage import gallery_storage, imagekit_transform


class AlbumQuerySet(models.QuerySet):
    def public(self):
        """Albums the public gallery lists: shown, and with something to show.

        An album with no approved photograph and no cover is left out — an
        empty album on the gallery page is worse than none (St Nina hides an
        empty ministry album for the same reason). The annotations feed the
        album cards without a query per album.
        """
        first_photo = (
            Photo.objects.filter(album=OuterRef("pk"), is_approved=True)
            .order_by("order", "created_at").values("image")[:1]
        )
        return (
            self.filter(is_active=True)
            .annotate(
                live_count=Count("photos", filter=Q(photos__is_approved=True)),
                first_photo_name=Subquery(first_photo),
            )
            .filter(Q(live_count__gt=0) | (Q(cover_image__isnull=False) & ~Q(cover_image="")))
        )


class Album(models.Model):
    # Paths under /gallery/ that are pages of their own, not albums.
    RESERVED_SLUGS = ("upload",)

    title = models.CharField("Название", max_length=200)
    slug = models.SlugField(
        "Адрес страницы", max_length=220, unique=True, blank=True,
        help_text="Латиницей, через дефис. Пусто — соберётся из названия.",
    )
    description = models.TextField("Описание", blank=True)
    cover_image = models.ImageField(
        "Обложка", upload_to="gallery/covers/", storage=gallery_storage,
        blank=True, null=True,
        help_text="Необязательно. Без неё обложкой служит первая фотография альбома.",
    )
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    order = models.PositiveIntegerField("Порядок", default=0)
    is_active = models.BooleanField(
        "Показывать на сайте", default=True,
        help_text="Альбом, заведённый посетителем с формы загрузки, создаётся "
                  "скрытым: включите его, когда проверите фотографии.",
    )
    # The public album a ministry's photos are mirrored into (St Nina's
    # council/gallery_sync.py). The link lives here rather than on Ministry
    # because the ministries area owns that model; `ministry.gallery_album`
    # reads it from the other side. Left alone by the office: the sync sets it.
    ministry = models.OneToOneField(
        "ministries.Ministry", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="gallery_album", verbose_name="Служение",
        help_text="Альбом служения: его фотографии приходят из портала "
                  "служения. Заполняется автоматически.",
    )

    objects = AlbumQuerySet.as_manager()

    class Meta:
        ordering = ["order", "-created_at"]
        verbose_name = "Альбом"
        verbose_name_plural = "Альбомы"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug or self.slug in self.RESERVED_SLUGS:
            source = self.slug or getattr(self, "title_ru", None) or self.title
            self.slug = unique_slug(self, source, max_length=220,
                                    reserved=self.RESERVED_SLUGS, fallback="album")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("gallery:album", kwargs={"slug": self.slug})

    def get_cover(self):
        """The cover, else the first *approved* photograph.

        St Nina fell back to `photos.first()`, which could put a photo still
        waiting in the moderation queue on the public album card.
        """
        if self.cover_image:
            return self.cover_image
        first = self.photos.filter(is_approved=True).first()
        return first.image if first else None

    def cover_url(self, transform="w-600,h-450,fo-auto,q-80"):
        """Thumbnail URL for the album card (ImageKit-transformed when on CDN)."""
        if self.cover_image:
            return imagekit_transform(self.cover_image.url, transform)
        # AlbumQuerySet.public() annotates the first approved photo's file
        # name, so the gallery page builds its cards without a query each.
        name = getattr(self, "first_photo_name", None)
        if name:
            storage = Photo._meta.get_field("image").storage
            return imagekit_transform(storage.url(name), transform)
        cover = self.get_cover()
        return imagekit_transform(cover.url, transform) if cover else ""


class Photo(models.Model):
    album = models.ForeignKey(Album, on_delete=models.CASCADE, related_name="photos",
                              verbose_name="Альбом")
    image = models.ImageField("Фотография", upload_to="gallery/photos/", storage=gallery_storage)
    caption = models.CharField("Подпись", max_length=300, blank=True)
    order = models.PositiveIntegerField("Порядок", default=0)
    created_at = models.DateTimeField("Добавлена", auto_now_add=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="uploaded_photos",
        verbose_name="Загрузил (учётная запись)",
    )
    # Printed publicly under the album ("Фотографии прислали: …"); the e-mail
    # is for the office only and never shown.
    uploader_name = models.CharField("Имя приславшего", max_length=200, blank=True)
    uploader_email = models.EmailField("E-mail приславшего", blank=True)
    is_approved = models.BooleanField(
        "Одобрена", default=False,
        help_text="В галерее видны только одобренные фотографии.",
    )
    is_hero = models.BooleanField(
        "На главной (баннер)", default=False,
        help_text=(
            "Показывать этот снимок широкой полосой на главной странице. "
            "Выбирайте горизонтальный, светлый кадр с запасом по краям — его "
            "обрежут в полосу. Если отмечено несколько, первыми идут новые."
        ),
    )
    # The ministry photo this row mirrors (St Nina's MinistryPhoto.gallery_photo,
    # held on this side because the ministries area owns MinistryPhoto). The
    # mirror shares the ministry photo's stored file by name, so deleting the
    # ministry photo deletes this row with it and never a second file.
    ministry_photo = models.OneToOneField(
        "ministries.MinistryPhoto", on_delete=models.CASCADE, null=True, blank=True,
        related_name="gallery_photo", verbose_name="Фото служения",
        help_text="Копия фотографии из портала служения. Заполняется автоматически.",
    )

    class Meta:
        ordering = ["order", "created_at"]
        verbose_name = "Фотография"
        verbose_name_plural = "Фотографии"

    def __str__(self):
        return f"{self.album.title} — {self.caption or self.pk}"

    @property
    def thumb_url(self):
        """Grid-sized image (ImageKit-transformed when served from the CDN)."""
        return imagekit_transform(self.image.url, "w-800,h-600,fo-auto,q-80")

    @property
    def large_url(self):
        """Full-size image for the lightbox."""
        return imagekit_transform(self.image.url, "w-1600,q-82")

    @property
    def banner_url(self):
        """The home page's banner crop: a wide band, not a grid tile.

        ``fo-auto`` lets ImageKit keep the faces in frame when it cuts a
        1760x740 band out of a photograph that was never taken for one.
        Without the CDN the original is served and CSS does the cropping.
        """
        return imagekit_transform(self.image.url, "w-1760,h-740,fo-auto,q-82")


# ══════════════════════════════════════════════════════════════════════════
#  Videos
#
#  A video reaches the site one of two ways:
#    · a YouTube / Vimeo link  — what a parish usually has
#    · an uploaded file        — handed to Bunny Stream, which transcodes it
#                                and serves adaptive HLS (see bunny_stream.py)
#  With no Bunny keys the upload simply falls back to ordinary storage, so
#  nothing here needs an account to work.
# ══════════════════════════════════════════════════════════════════════════

class VideoCategory(models.Model):
    """A shelf of videos — Богослужения, Проповеди, Хор, Приходская жизнь…

    The slug matters: the Talks page asks for `talks` and `lectures`, so
    renaming a category is safe but re-slugging it quietly empties that page.
    """
    title = models.CharField("Название", max_length=120)
    slug = models.SlugField("Адрес", max_length=120, unique=True)
    description = models.CharField("Описание", max_length=300, blank=True)
    playlist_url = models.URLField(
        "Плейлист на YouTube", blank=True,
        help_text="Необязательно: ссылка «Весь плейлист на YouTube» на странице бесед.",
    )
    order = models.PositiveIntegerField("Порядок", default=0)
    is_active = models.BooleanField("Показывать", default=True)

    class Meta:
        ordering = ["order", "title"]
        verbose_name = "Раздел видео"
        verbose_name_plural = "Разделы видео"

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return f"{reverse('videos:list')}?category={self.slug}"

    @property
    def live_count(self):
        return self.videos.filter(is_published=True).count()


class VideoQuerySet(models.QuerySet):
    def published(self):
        return self.filter(is_published=True)

    def featured(self):
        """Published videos, the featured ones first — what the home page
        shows. Falls back to the newest video when nobody has ticked
        "featured", so that section is never empty by accident."""
        return self.published().order_by("-is_featured", "order", "-created_at")


class Video(models.Model):
    VIDEO_FILE_EXTENSIONS = ("mp4", "mov", "m4v", "webm", "avi", "mkv")

    category = models.ForeignKey(
        VideoCategory, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="videos", verbose_name="Раздел",
    )
    title = models.CharField("Название", max_length=200)
    slug = models.SlugField("Адрес страницы", max_length=220, unique=True, blank=True,
                            help_text="Пусто — соберётся из названия.")
    description = models.TextField("Описание", blank=True)

    video_url = models.URLField(
        "Ссылка на YouTube или Vimeo", blank=True,
        help_text="Скопируйте адрес из строки браузера.",
    )
    video_file = models.FileField(
        "Файл видео", upload_to="gallery/videos/", storage=gallery_storage,
        blank=True, max_length=500,
        help_text="Или загрузите сам файл. Если подключён Bunny Stream, файл "
                  "уходит туда, и здесь ничего тяжёлого не хранится.",
    )
    bunny_video_guid = models.CharField(
        "ID в Bunny Stream", max_length=64, blank=True, default="",
        help_text="Заполняется сам, когда файл загружен в Bunny Stream.",
    )
    poster = models.ImageField(
        "Заставка", upload_to="gallery/video-posters/", storage=gallery_storage,
        blank=True, null=True,
        help_text="Необязательно. Без неё берётся кадр от YouTube или Bunny.",
    )

    recorded_on = models.DateField("Дата записи", null=True, blank=True,
                                   help_text="День службы или события.")
    SPOKEN_LANGUAGES = [("ru", "Русский"), ("en", "Английский")]
    spoken_language = models.CharField(
        "Язык записи", max_length=2, blank=True, default="", choices=SPOKEN_LANGUAGES,
        help_text="На каком языке говорят в записи: на странице бесед "
                  "у каждой записи указан язык.")
    is_published = models.BooleanField(
        "Опубликовано", default=True, help_text="Без галочки видео скрыто с сайта.")
    is_featured = models.BooleanField(
        "Избранное", default=False,
        help_text="Избранные видео открывают страницу «Видео» и могут "
                  "показываться на главной.")
    order = models.PositiveIntegerField("Порядок", default=0)
    created_at = models.DateTimeField("Добавлено", auto_now_add=True)

    objects = VideoQuerySet.as_manager()

    # Paths under /videos/ that are pages of their own, not videos.
    RESERVED_SLUGS = ("talks",)

    class Meta:
        ordering = ["order", "-recorded_on", "-created_at"]
        verbose_name = "Видео"
        verbose_name_plural = "Видео"

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug or self.slug in self.RESERVED_SLUGS:
            source = self.slug or getattr(self, "title_ru", None) or self.title
            self.slug = unique_slug(self, source, max_length=220,
                                    reserved=self.RESERVED_SLUGS, fallback="video")
        super().save(*args, **kwargs)

    def clean(self):
        if not (self.video_url or self.video_file or self.bunny_video_guid):
            raise ValidationError(
                _("Укажите ссылку на YouTube или Vimeo — или загрузите файл.")
            )
        if self.video_url and not self.embed_url and not self.bunny_video_guid:
            raise ValidationError({
                "video_url": _("На странице можно показать только ссылки YouTube "
                               "и Vimeo. Загрузите файл или проверьте адрес."),
            })

    def get_absolute_url(self):
        return reverse("videos:detail", args=[self.slug])

    # ── Where the video actually lives ──────────────────────────────────
    @property
    def source(self):
        """'bunny' | 'youtube' | 'vimeo' | 'file' | '' — drives the template."""
        if self.bunny_video_guid:
            return "bunny"
        if self.youtube_id:
            return "youtube"
        if self.vimeo_id:
            return "vimeo"
        if self.video_file:
            return "file"
        return ""

    @property
    def youtube_id(self):
        url = (self.video_url or "").strip()
        if not url or "youtu" not in url:
            return ""
        if "youtube.com/watch" in url:
            qs = parse_qs(urlparse(url).query)
            return (qs.get("v") or [""])[0]
        for marker in ("youtu.be/", "/embed/", "/live/", "/shorts/"):
            if marker in url:
                return url.split(marker, 1)[1].split("?")[0].split("/")[0].split("&")[0]
        return ""

    @property
    def vimeo_id(self):
        url = (self.video_url or "").strip()
        if "vimeo.com" not in url:
            return ""
        tail = url.split("vimeo.com", 1)[1]
        if tail.startswith("/video/"):
            tail = tail[len("/video/"):]
        candidate = tail.strip("/").split("?")[0].split("/")[0]
        return candidate if candidate.isdigit() else ""

    # ── URLs the templates use ──────────────────────────────────────────
    @property
    def embed_url(self):
        """An address that can go straight into an <iframe> src."""
        if self.bunny_video_guid:
            from . import bunny_stream
            return bunny_stream.embed_url(self.bunny_video_guid)
        if self.youtube_id:
            return f"https://www.youtube-nocookie.com/embed/{self.youtube_id}"
        if self.vimeo_id:
            return f"https://player.vimeo.com/video/{self.vimeo_id}"
        return ""

    @property
    def file_url(self):
        """Direct file URL — only used when there is no Stream/YouTube copy,
        i.e. an upload made while Bunny Stream was switched off."""
        if self.bunny_video_guid or not self.video_file:
            return ""
        return self.video_file.url

    @property
    def hls_url(self):
        if not self.bunny_video_guid:
            return ""
        from . import bunny_stream
        return bunny_stream.hls_url(self.bunny_video_guid)

    @property
    def watch_url(self):
        """Where a "watch on YouTube" link should point — the original link when
        there is one, otherwise our own page."""
        return (self.video_url or "").strip() or self.get_absolute_url()

    def _poster_override(self, transform):
        if self.poster:
            return imagekit_transform(self.poster.url, transform)
        return ""

    @property
    def thumb_url(self):
        """Card-sized still for the grid."""
        own = self._poster_override("w-640,h-360,fo-auto,q-80")
        if own:
            return own
        if self.bunny_video_guid:
            from . import bunny_stream
            return bunny_stream.thumbnail_url(self.bunny_video_guid)
        if self.youtube_id:
            # hqdefault exists for every video; maxresdefault does not.
            return f"https://img.youtube.com/vi/{self.youtube_id}/hqdefault.jpg"
        return ""

    @property
    def poster_url(self):
        """Large still for the player and the home-page panel."""
        own = self._poster_override("w-1280,q-82")
        if own:
            return own
        if self.bunny_video_guid:
            from . import bunny_stream
            return bunny_stream.thumbnail_url(self.bunny_video_guid)
        if self.youtube_id:
            return f"https://img.youtube.com/vi/{self.youtube_id}/maxresdefault.jpg"
        return ""

    @property
    def has_media(self):
        return bool(self.embed_url or self.file_url)
