from django.contrib import admin, messages

from . import push
from .models import Device, PushMessage


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    """Только для чтения: телефоны подключаются сами, из приложения."""

    list_display = ["platform", "lang", "announcements", "services", "feasts",
                    "is_active", "updated_at", "last_error"]
    list_filter = ["platform", "lang", "is_active"]
    readonly_fields = [f.name for f in Device._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PushMessage)
class PushMessageAdmin(admin.ModelAdmin):
    list_display = ["title_ru", "topic", "created_at", "sent_at", "sent_count", "failed_count"]
    list_filter = ["topic", "sent_at"]
    search_fields = ["title_ru", "title_en", "body_ru", "body_en"]
    fieldsets = [
        (None, {
            "fields": ["topic", "title_ru", "body_ru", "announcement"],
            "description": "Уведомление уходит на телефоны с приложением прихода, где "
                           "включена выбранная тема. Сохраните его, затем в списке "
                           "отметьте и выберите действие «Отправить на телефоны». "
                           "Повторно одно уведомление не отправляется.",
        }),
        ("По-английски", {
            "fields": ["title_en", "body_en"],
            "classes": ["collapse"],
            "description": "Необязательно: без перевода английские телефоны получат русский текст.",
        }),
        ("Отправка", {
            "fields": ["sent_at", "sent_count", "failed_count", "dedupe_key", "created_at"],
        }),
    ]
    readonly_fields = ["sent_at", "sent_count", "failed_count", "dedupe_key", "created_at"]
    actions = ["send_now"]

    def get_readonly_fields(self, request, obj=None):
        # What went out stays as it went out: the record is the record.
        if obj is not None and obj.sent_at:
            return [f.name for f in PushMessage._meta.fields if f.name != "id"]
        return self.readonly_fields

    @admin.action(description="Отправить на телефоны")
    def send_now(self, request, queryset):
        for message in queryset:
            if message.sent_at:
                self.message_user(
                    request, f"«{message}» уже отправлено — повторно не отправляется.",
                    level=messages.WARNING)
                continue
            sent, failed = push.send(message)
            level = messages.SUCCESS if not failed else messages.WARNING
            self.message_user(
                request, f"«{message}»: доставлено на {sent} тел., не доставлено — {failed}.",
                level=level)
