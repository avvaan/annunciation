"""Content from apps that are being built in parallel and may not be installed.

The chat bot (and the phone app's API) read parish news, events, the photo
gallery, the blog and the sent newsletters. Those apps are not on ``main``
yet. Every read of them goes through this module, which:

* checks ``apps.is_installed(...)`` and ``apps.get_model(...)`` inside a
  ``try``, so a missing app is simply an empty source, never an error;
* keeps the **field names it assumes in one place** — ``SOURCES`` below.
  They are taken from St Nina's models. When an app lands with different
  names, adjust its entry here and nothing else has to change.

A source whose table is not migrated yet, or whose fields differ from what is
written here, fails only its own lines: callers wrap each source in a guard
(see ``chat.knowledge``) and log the error.
"""
from __future__ import annotations

import logging

from django.apps import apps
from django.urls import NoReverseMatch, reverse

logger = logging.getLogger(__name__)


# ── The assumptions, in one place ──────────────────────────────────────────
# ``model``     app_label.ModelName
# ``public``    the filter that keeps only what the public site shows
# ``order``     newest / soonest first
# ``fields``    our name → the model's field name
# ``detail``    URL names to try for one item, first that reverses wins
#               (used only when the model has no get_absolute_url())
# ``detail_arg`` which of our fields is the URL argument
# ``index``     URL names to try for the list page
SOURCES = {
    "news": {
        "model": "news.NewsPost",
        "public": {"published": True},
        "order": ("-created_at",),
        "fields": {"title": "title", "body": "content", "slug": "slug",
                   "date": "created_at", "image": "image", "author": "author"},
        "detail": ("news:detail", "news:news_detail", "news:post", "news_detail"),
        "detail_arg": "slug",
        "index": ("news:list", "news:news_list", "news:index", "news_list"),
    },
    "events": {
        "model": "events.Event",
        "public": {"is_active": True},
        "order": ("date", "time"),
        "fields": {"title": "title", "body": "description", "date": "date",
                   "time": "time", "location": "location"},
        "detail": ("events:detail", "events:event_detail"),
        "detail_arg": "pk",
        "index": ("events:list", "events:event_list", "events:index", "event_list"),
    },
    "blog": {
        "model": "blog.BlogPost",
        "public": {"is_published": True},
        "order": ("-published_at",),
        "fields": {"title": "title", "excerpt": "excerpt", "body": "html_content",
                   "slug": "slug", "date": "published_at", "category": "category"},
        # BlogPost.category: 'post' or 'sermon' (St Nina's CATEGORY_SERMON).
        "sermon_value": "sermon",
        "detail": ("blog:post", "blog:detail", "blog:post_detail"),
        "detail_arg": "slug",
        "index": ("blog:list", "blog:index", "blog_list"),
    },
    "albums": {
        "model": "gallery.Album",
        "public": {"is_active": True},
        "order": ("order", "-created_at"),
        "fields": {"title": "title", "body": "description"},
        "detail": ("gallery:album", "gallery:album_detail", "gallery_album"),
        "detail_arg": "pk",
        "index": ("gallery:list", "gallery:index", "gallery:gallery_list", "gallery_list"),
    },
    "photos": {
        # Photo.is_approved is the gallery's own moderation flag: an
        # unapproved photo waits in the office's queue and is not shown.
        "model": "gallery.Photo",
        "public": {"is_approved": True},
        "order": ("-created_at",),
        "fields": {"album": "album", "image": "image", "caption": "caption",
                   "approved": "is_approved", "uploader_name": "uploader_name",
                   "uploader_email": "uploader_email", "uploaded_by": "uploaded_by"},
    },
    "campaigns": {
        # Only campaigns actually sent: a draft is not parish news yet.
        "model": "newsletter.EmailCampaign",
        "public": {"status": "sent"},
        "order": ("-sent_at", "-created_at"),
        "fields": {"title": "subject", "preheader": "preheader",
                   "body": "html_content", "date": "sent_at",
                   "created": "created_at",
                   # The reverse one-to-one St Nina's BlogPost.campaign makes:
                   # a mailing also published as a blog post is indexed once,
                   # as the post.
                   "blog_post": "blog_post"},
        "index": ("blog:list", "newsletter:archive"),
    },
}


def model(key):
    """The model class behind a source, or None when its app is absent."""
    spec = SOURCES.get(key)
    if not spec:
        return None
    app_label, _, model_name = spec["model"].partition(".")
    try:
        if not apps.is_installed(app_label) and app_label not in apps.app_configs:
            return None
        return apps.get_model(app_label, model_name)
    except (LookupError, ValueError):
        return None


def available(key):
    return model(key) is not None


def field(key, name):
    """The model's field name for one of our names."""
    return SOURCES[key]["fields"].get(name, name)


def value(key, obj, name, default=""):
    """``obj``'s value for one of our field names, or ``default``."""
    attr = field(key, name)
    try:
        val = getattr(obj, attr, default)
    except Exception:  # e.g. a reverse one-to-one with no row
        return default
    return default if val is None else val


def both_languages(key, obj, name):
    """The Russian and English text of a (possibly translated) field.

    The site is Russian first and English falls back to Russian, so search
    should match a query in either language. A field that is not translated
    simply gives its one value.
    """
    attr = field(key, name)
    return text_in_both(obj, attr)


def text_in_both(obj, attr):
    values = []
    for suffix in ("_ru", "_en"):
        val = getattr(obj, attr + suffix, None)
        if val and val not in values:
            values.append(str(val))
    if not values:
        val = getattr(obj, attr, None)
        if val:
            values.append(str(val))
    return " ".join(values)


def public(key):
    """The public queryset of a source, newest/soonest first, or None."""
    cls = model(key)
    if cls is None:
        return None
    spec = SOURCES[key]
    return cls._default_manager.filter(**spec.get("public", {})).order_by(*spec.get("order", ()))


def first_url(names, args=None):
    """The first URL name in ``names`` that reverses, or ''."""
    for name in names or ():
        try:
            return reverse(name, args=list(args or []))
        except NoReverseMatch:
            continue
    return ""


def detail_url(key, obj):
    """Where one item lives on the site, under the active language."""
    get_url = getattr(obj, "get_absolute_url", None)
    if callable(get_url):
        try:
            return get_url()
        except Exception:
            pass
    spec = SOURCES[key]
    arg_name = spec.get("detail_arg", "pk")
    arg = obj.pk if arg_name == "pk" else value(key, obj, arg_name)
    return first_url(spec.get("detail"), [arg]) or index_url(key)


def index_url(key):
    return first_url(SOURCES[key].get("index"))
