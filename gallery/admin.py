from django import forms
from django.contrib import admin, messages
from django.core.files.uploadedfile import UploadedFile
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.html import format_html
from modeltranslation.admin import TranslationAdmin, TranslationTabularInline

from . import bunny_stream
from .forms import BulkPhotoUploadForm
from .models import Album, Photo, Video, VideoCategory


class PhotoInline(TranslationTabularInline):
    model = Photo
    extra = 1
    fields = ["image", "caption", "is_approved", "order"]


@admin.register(Album)
class AlbumAdmin(TranslationAdmin):
    list_display = ["title", "source", "order", "is_active", "approved_count",
                    "pending_count", "upload_link", "created_at"]
    list_editable = ["order", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["title", "description"]
    prepopulated_fields = {"slug": ("title",)}
    readonly_fields = ["ministry"]
    inlines = [PhotoInline]
    fieldsets = (
        (None, {"fields": ("title", "slug", "description", "cover_image")}),
        ("На сайте", {"fields": ("is_active", "order", "ministry")}),
    )

    @admin.display(description="Добавить фото")
    def upload_link(self, obj):
        """Straight from the album to the batch upload, with this album
        already chosen — the album's own "add photographs" door."""
        url = reverse("admin:gallery_photo_bulk_upload")
        return format_html('<a href="{}?album={}">Загрузить пачкой</a>', url, obj.pk)

    @admin.display(description="Откуда")
    def source(self, obj):
        """A ministry album is filled by the portal: its name follows the
        ministry's, and photos come and go with the ministry's own gallery."""
        if obj.ministry_id is None:
            return "—"
        return format_html("служение <b>{}</b>", obj.ministry.name)

    @admin.display(description="Видны")
    def approved_count(self, obj):
        return obj.photos.filter(is_approved=True).count()

    @admin.display(description="Ждут проверки")
    def pending_count(self, obj):
        n = obj.photos.filter(is_approved=False).count()
        if n:
            return format_html('<b style="color:#a13a3a">{}</b>', n)
        return "—"

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("ministry")


@admin.register(Photo)
class PhotoAdmin(TranslationAdmin):
    change_list_template = "admin/gallery/photo/change_list.html"
    list_display = ["thumb", "album", "caption", "uploader_name", "uploader_email",
                    "is_approved", "is_hero", "created_at"]
    list_editable = ["is_approved", "is_hero"]
    list_filter = ["is_approved", "is_hero", "album"]
    search_fields = ["caption", "uploader_name", "uploader_email"]
    readonly_fields = ["thumb", "uploaded_by", "uploader_name", "uploader_email",
                       "created_at", "ministry_photo"]
    ordering = ["is_approved", "-created_at"]
    actions = ["approve_photos", "reject_photos"]
    list_select_related = ["album"]

    fieldsets = (
        ("Фотография", {
            "fields": ("thumb", "album", "image", "caption", "order", "is_approved", "is_hero"),
        }),
        ("Кто прислал", {
            "fields": ("uploader_name", "uploader_email", "uploaded_by", "created_at",
                       "ministry_photo"),
        }),
    )

    @admin.display(description="Снимок")
    def thumb(self, obj):
        if obj.image:
            return format_html(
                '<img src="{}" alt="" style="height:56px;border-radius:4px;object-fit:cover;">',
                obj.thumb_url)
        return "—"

    @admin.action(description="Одобрить выбранные фотографии")
    def approve_photos(self, request, queryset):
        updated = queryset.update(is_approved=True)
        self.message_user(request, f"Одобрено и видно на сайте: {updated}.")
        # A new album named on the public form is created hidden; approving
        # its photos does not show it on its own, so say so.
        hidden = Album.objects.filter(photos__in=queryset, is_active=False).distinct()
        for album in hidden:
            self.message_user(
                request,
                f"Альбом «{album.title}» скрыт — включите «Показывать на сайте», "
                f"чтобы фотографии появились в галерее.",
                level=messages.WARNING,
            )

    @admin.action(description="Вернуть выбранные на проверку")
    def reject_photos(self, request, queryset):
        updated = queryset.update(is_approved=False)
        self.message_user(request, f"Снято с сайта и возвращено на проверку: {updated}.")

    # ── Adding a batch rather than a row at a time ──────────────────────
    def get_urls(self):
        return [
            path(
                "upload/",
                self.admin_site.admin_view(self.bulk_upload_view),
                name="gallery_photo_bulk_upload",
            ),
        ] + super().get_urls()

    def bulk_upload_view(self, request):
        """One file picker, many photographs, one album.

        `?album=<pk>` pre-selects an album, so the link on the albums list
        lands here with the answer already filled in.
        """
        if not self.has_add_permission(request):
            return redirect("admin:gallery_photo_changelist")
        if request.method == "POST":
            form = BulkPhotoUploadForm(request.POST, request.FILES)
            if form.is_valid():
                album, photos = form.save(user=request.user)
                messages.success(request, (
                    f"Добавлено фотографий в альбом «{album.title}»: {len(photos)}. "
                    + ("Они уже видны в галерее."
                       if form.cleaned_data["is_approved"]
                       else "Они ждут одобрения.")
                ))
                return redirect(
                    f"{reverse('admin:gallery_photo_changelist')}"
                    f"?album__id__exact={album.pk}")
        else:
            form = BulkPhotoUploadForm(initial={"album": request.GET.get("album") or None})

        return render(request, "admin/gallery/photo/bulk_upload.html", {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Загрузить фотографии пачкой",
            "form": form,
        })


# ══════════════════════════════════════════════════════════════════════════
#  Videos
# ══════════════════════════════════════════════════════════════════════════

@admin.register(VideoCategory)
class VideoCategoryAdmin(TranslationAdmin):
    list_display = ["title", "slug", "live_count", "order", "is_active"]
    list_editable = ["order", "is_active"]
    prepopulated_fields = {"slug": ("title",)}

    @admin.display(description="Видео на сайте")
    def live_count(self, obj):
        return obj.live_count


class VideoAdminForm(forms.ModelForm):
    """Adds the two things the plain ModelForm can't say on its own: that one
    of link-or-file is required, and — when Bunny Stream has no keys — that an
    uploaded file will be served raw rather than transcoded."""

    class Meta:
        model = Video
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "video_file" in self.fields and not bunny_stream.is_configured():
            self.fields["video_file"].help_text = (
                "Bunny Stream не подключён, поэтому загруженный файл хранится и "
                "отдаётся как есть — годится для короткого ролика, но целая "
                "служба будет грузиться долго. Лучше ссылка на YouTube, пока "
                "не задан BUNNY_STREAM_API_KEY."
            )

    def clean(self):
        cleaned = super().clean()
        has_file = bool(cleaned.get("video_file"))
        has_link = bool((cleaned.get("video_url") or "").strip())
        has_guid = bool(self.instance and self.instance.bunny_video_guid)
        if not (has_file or has_link or has_guid):
            raise forms.ValidationError(
                "Укажите ссылку на YouTube или Vimeo — или загрузите файл."
            )
        return cleaned


@admin.register(Video)
class VideoAdmin(TranslationAdmin):
    form = VideoAdminForm
    list_display = ["thumb", "title", "category", "source_label",
                    "recorded_on", "is_featured", "is_published", "order"]
    list_editable = ["is_featured", "is_published", "order"]
    list_filter = ["is_published", "is_featured", "category", "spoken_language"]
    search_fields = ["title", "description", "video_url"]
    readonly_fields = ["preview", "bunny_video_guid", "created_at"]
    prepopulated_fields = {"slug": ("title",)}
    actions = ["publish_videos", "unpublish_videos"]
    list_select_related = ["category"]

    fieldsets = (
        ("Видео", {
            "fields": ("preview", "title", "slug", "category", "description"),
        }),
        ("Откуда играет", {
            "fields": ("video_url", "video_file", "bunny_video_guid", "poster"),
            "description": "Вставьте ссылку на YouTube/Vimeo <em>или</em> "
                           "загрузите файл — не то и другое. Загруженный файл "
                           "уходит в Bunny Stream, который его перекодирует; "
                           "здесь остаётся только его номер.",
        }),
        ("На сайте", {
            "fields": ("recorded_on", "spoken_language", "is_featured",
                       "is_published", "order", "created_at"),
        }),
    )

    # ── The upload itself ────────────────────────────────────────────────
    def save_model(self, request, obj, form, change):
        """Route a freshly uploaded file to Bunny Stream before Django writes
        it to storage — once `video_file` is cleared here, the FileField never
        touches storage at all."""
        upload = form.cleaned_data.get("video_file")
        if isinstance(upload, UploadedFile):
            if bunny_stream.is_configured():
                previous = obj.bunny_video_guid
                from core.models import SiteSettings
                parish = SiteSettings.get_solo().parish_name_short
                try:
                    guid = bunny_stream.create_and_upload(
                        upload, title=f"{obj.title} — {parish}")
                except Exception as e:  # network, bad key, file too large…
                    self.message_user(
                        request,
                        f"Не удалось загрузить в Bunny Stream ({e}). Файл сохранён "
                        f"как обычная загрузка — он будет играть, но без "
                        f"перекодирования.",
                        level=messages.ERROR,
                    )
                else:
                    obj.bunny_video_guid = guid
                    obj.video_file = None
                    if previous and previous != guid:
                        bunny_stream.delete_video(previous)
                    self.message_user(
                        request,
                        "Загружено в Bunny Stream. Перекодирование идёт в фоне — "
                        "несколько минут плеер показывает «processing», потом "
                        "начинает играть.",
                        level=messages.INFO,
                    )
            else:
                self.message_user(
                    request,
                    "Сохранено, но Bunny Stream не подключён — файл отдаётся "
                    "как есть, без перекодирования.",
                    level=messages.WARNING,
                )
        super().save_model(request, obj, form, change)

    # ── Display helpers ──────────────────────────────────────────────────
    @admin.display(description="")
    def thumb(self, obj):
        src = obj.thumb_url
        if src:
            return format_html(
                '<img src="{}" alt="" style="width:96px;height:54px;object-fit:cover;'
                'border-radius:4px;">', src)
        return "—"

    @admin.display(description="Просмотр")
    def preview(self, obj):
        if not obj.pk:
            return "—"
        embed = obj.embed_url
        if embed:
            return format_html(
                '<iframe src="{}" width="440" height="248" style="border:0;'
                'border-radius:8px;background:#000;" allowfullscreen '
                'referrerpolicy="strict-origin-when-cross-origin"></iframe>',
                embed)
        if obj.file_url:
            return format_html(
                '<video src="{}" controls style="max-width:440px;'
                'border-radius:8px;"></video>', obj.file_url)
        return "—"

    @admin.display(description="Откуда играет")
    def source_label(self, obj):
        return {
            "bunny": "Bunny Stream",
            "youtube": "YouTube",
            "vimeo": "Vimeo",
            "file": "Загруженный файл",
        }.get(obj.source, "—")

    @admin.action(description="Опубликовать выбранные видео")
    def publish_videos(self, request, queryset):
        n = queryset.update(is_published=True)
        self.message_user(request, f"Видео на сайте: {n}.")

    @admin.action(description="Скрыть выбранные видео")
    def unpublish_videos(self, request, queryset):
        n = queryset.update(is_published=False)
        self.message_user(request, f"Скрыто с сайта: {n}.")
