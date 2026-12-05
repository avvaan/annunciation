from django.conf import settings
from django.contrib import admin
from django.shortcuts import redirect
from django.urls import NoReverseMatch, reverse
from django.utils.html import format_html

from . import integrations
from .models import ChatSettings, Conversation, Message, PhotoSubmission


@admin.register(ChatSettings)
class ChatSettingsAdmin(admin.ModelAdmin):
    """The singleton. Adding a second row, or deleting the one, is blocked —
    the site reads pk=1 and nothing else."""

    fieldsets = (
        (None, {"fields": ("enabled",)}),
        ("Что боту нужно знать", {
            "fields": ("extra_knowledge",),
            "description": (
                "Бот и так читает открытые страницы сайта — расписание, "
                "объявления, духовенство, требы, записки, школу, "
                "строительство, историю — а также адрес, телефон и почту из "
                "настроек сайта. Сюда пишите только то, чего на сайте нет."
            ),
        }),
        ("Фотографии из чата", {
            "fields": ("photo_uploads_enabled", "photo_album_title", "daily_photo_limit"),
            "description": (
                "Бот смотрит на каждую фотографию, прежде чем она куда-то "
                "попадёт: обычный снимок приходской жизни сразу публикуется "
                "в галерее; всё, в чём бот не уверен (и любая фотография, где "
                "ребёнок один), откладывается и ждёт вас среди "
                "неодобренных фотографий галереи; явно неподходящее "
                "отклоняется и не сохраняется. Любую опубликованную "
                "фотографию можно снять одной галочкой."
            ),
        }),
        ("Дополнительно", {
            "fields": ("persona", "daily_message_limit"),
            "classes": ("collapse",),
        }),
    )

    def has_add_permission(self, request):
        return not ChatSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect("admin:chat_chatsettings_change", ChatSettings.load().pk)

    def render_change_form(self, request, context, *args, **kwargs):
        if not getattr(settings, "ANTHROPIC_API_KEY", ""):
            self.message_user(
                request,
                "На сервере не задан ключ ANTHROPIC_API_KEY — чат на сайте не "
                "показывается, даже когда он здесь включён.",
                level="warning",
            )
        return super().render_change_form(request, context, *args, **kwargs)


class MessageInline(admin.TabularInline):
    model = Message
    extra = 0
    can_delete = False
    fields = ("created_at", "role", "body")
    readonly_fields = ("created_at", "role", "body")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Conversation)
class ConversationAdmin(admin.ModelAdmin):
    """Read-only: what visitors asked the bot, and what it answered.

    Worth reading now and then — the questions people actually ask are a good
    list of what the website should say more clearly.
    """

    list_display = ("__str__", "language", "message_count", "first_question",
                    "started_at", "last_message_at")
    list_filter = ("language", "started_at")
    search_fields = ("messages__body", "user__username", "user__email")
    date_hierarchy = "started_at"
    inlines = [MessageInline]
    readonly_fields = ("user", "session_key", "language", "started_at", "last_message_at")

    def get_queryset(self, request):
        return super().get_queryset(request).distinct()

    @admin.display(description="Сообщений")
    def message_count(self, obj):
        return obj.messages.count()

    @admin.display(description="Первый вопрос")
    def first_question(self, obj):
        first = obj.messages.filter(role=Message.ROLE_VISITOR).first()
        if not first:
            return "—"
        return first.body[:90] + ("…" if len(first.body) > 90 else "")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Viewable (the inline shows the thread), never editable.
        return False


@admin.register(PhotoSubmission)
class PhotoSubmissionAdmin(admin.ModelAdmin):
    """What the bot has been sent, and what it decided.

    Read-only: the decision is history. To change what the public sees, tick
    or untick the photo itself in the gallery — the link is in each row.
    """

    list_display = ("created_at", "verdict", "thumbnail", "caption", "reason", "gallery_link")
    list_filter = ("verdict", "created_at")
    search_fields = ("caption", "reason", "note")
    date_hierarchy = "created_at"
    readonly_fields = ("conversation", "photo_id", "verdict", "reason", "caption",
                       "note", "created_at", "thumbnail", "gallery_link")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @staticmethod
    def _photo(obj):
        if not obj.photo_id:
            return None
        Photo = integrations.model("photos")
        if Photo is None:
            return None
        return Photo._default_manager.filter(pk=obj.photo_id).first()

    @admin.display(description="Фото")
    def thumbnail(self, obj):
        photo = self._photo(obj)
        image = getattr(photo, integrations.field("photos", "image"), None) if photo else None
        if not image:
            return "—"
        try:
            url = image.url
        except Exception:
            return "—"
        return format_html('<img src="{}" alt="" style="max-height:70px;border-radius:4px;">', url)

    @admin.display(description="В галерее")
    def gallery_link(self, obj):
        photo = self._photo(obj)
        if photo is None:
            return "—"
        approved = integrations.value("photos", photo, "approved", False)
        state = "опубликована" if approved else "ждёт решения"
        opts = photo._meta
        try:
            url = reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=[photo.pk])
        except NoReverseMatch:
            return state
        return format_html('<a href="{}">{}</a>', url, state)
