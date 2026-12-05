from django.contrib import admin
from modeltranslation.admin import TranslationAdmin

from .models import NewsPost


@admin.register(NewsPost)
class NewsPostAdmin(TranslationAdmin):
    list_display = ["title", "published_at", "is_published", "author"]
    list_editable = ["is_published"]
    list_filter = ["is_published", "published_at"]
    search_fields = ["title", "summary", "content", "author"]
    prepopulated_fields = {"slug": ("title",)}
    date_hierarchy = "published_at"
    fieldsets = (
        (None, {"fields": ("title", "slug", "summary", "content", "image")}),
        ("Публикация", {
            "fields": ("is_published", "published_at", "author"),
            "description": "Дата в будущем придержит новость до этого дня: "
                           "её можно подготовить заранее.",
        }),
    )
