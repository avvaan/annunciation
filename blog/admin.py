from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html
from modeltranslation.admin import TranslationAdmin

from newsletter.admin import HTML_SOURCE_STYLE, HtmlSourceTextarea

from .models import BlogPost


@admin.register(BlogPost)
class BlogPostAdmin(TranslationAdmin):
    list_display = ("title", "category", "published_at", "is_published", "body_format", "campaign_link")
    list_filter = ("category", "is_published", "body_format", "published_at")
    search_fields = ("title", "excerpt", "slug")
    prepopulated_fields = {"slug": ("title",)}
    readonly_fields = ("created_at", "campaign_link")
    date_hierarchy = "published_at"
    list_editable = ("is_published",)
    ordering = ("-published_at",)

    fieldsets = (
        (None, {
            "fields": ("title", "slug", "category", "is_published", "published_at"),
        }),
        ("Текст", {
            "fields": ("excerpt", "body_format", "html_content"),
            "description": "Русский текст — основной; английский можно не заполнять, "
                           "тогда на английской версии сайта покажется русский.",
        }),
        ("Изображение", {
            "fields": ("featured_image", "featured_image_url", "image_credit", "featured_image_source_url"),
        }),
        ("Служебное", {
            "classes": ("collapse",),
            "fields": ("campaign_link", "created_at"),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        # html_content_ru / html_content_en: a mailing is a whole e-mail
        # document, an article is plain HTML — both are edited as readable
        # source, one block per line, never through a rich-text editor that
        # would strip a mailing's table layout.
        if db_field.name.startswith("html_content") and formfield is not None:
            formfield.widget = HtmlSourceTextarea(attrs={
                "rows": 24, "spellcheck": "false", "style": HTML_SOURCE_STYLE,
            })
        return formfield

    @admin.display(description="Рассылка")
    def campaign_link(self, obj):
        if not obj or not obj.campaign_id:
            return "—"
        url = reverse("admin:newsletter_emailcampaign_change", args=[obj.campaign_id])
        return format_html('<a href="{}">{}</a>', url, obj.campaign)
