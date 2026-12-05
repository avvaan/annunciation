"""The raw rows behind the visits panel, read-only.

The panel on the admin's first page is what the office reads; this list is
for the odd question it cannot answer ("which pages did the people from
Facebook open this morning?"). Nobody adds or edits a page view — the site
writes them — and the visitor column is left out because it means nothing to
a reader: it is a code that changes every day.
"""

from django.contrib import admin

from .models import PageView


@admin.register(PageView)
class PageViewAdmin(admin.ModelAdmin):
    list_display = ("at", "path", "title", "lang", "device", "source")
    list_filter = ("day", "lang", "device", "source")
    search_fields = ("path", "title", "source")
    date_hierarchy = "day"
    list_per_page = 100
    fields = ("at", "day", "path", "title", "lang", "device", "source")
    readonly_fields = fields

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
