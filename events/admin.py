from django.contrib import admin
from modeltranslation.admin import TranslationAdmin

from .models import Event


@admin.register(Event)
class EventAdmin(TranslationAdmin):
    list_display = ["title", "date", "time", "location", "ministry", "is_active"]
    list_editable = ["is_active"]
    list_filter = ["is_active", "ministry", "date"]
    search_fields = ["title", "description", "location"]
    date_hierarchy = "date"
    fieldsets = (
        (None, {"fields": ("title", "date", "time", "end_time", "location", "description", "image")}),
        ("Ссылка", {"fields": ("link_url", "link_text"), "classes": ("collapse",)}),
        ("На сайте", {"fields": ("ministry", "is_active")}),
    )
