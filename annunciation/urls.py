from django.conf import settings
from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path, re_path
from django.conf.urls.i18n import i18n_patterns
from django.views.static import serve

from payments import views as payments_views


def healthz(request):
    """Health check of the web container (deploy/healthcheck.py).

    Touches no database: a slow or restarting Postgres must not make Docker
    restart the site or the autodeploy roll a good commit back.
    """
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("ckeditor5/", include("django_ckeditor_5.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    # Token-protected Coffee Hour API: one address in every language.
    path("api/ministries/coffee-hour/", include("ministries.api_urls")),
    # Machine endpoints of the blog and the newsletter (bearer token, JSON):
    # one path each, no /en/ twin. Ahead of the i18n pages below.
    path("blog/api/", include("blog.api_urls")),
    path("newsletter/api/", include("newsletter.api_urls")),
    # Council machine endpoints (amanu ingest, documents API): no language prefix.
    path("council/", include("council.api_urls")),
    # ── chat ── the chat widget's two endpoints: one URL for both languages
    # (the widget sends the page language), so outside i18n_patterns.
    path("chat/", include("chat.urls")),
    # ── chat ── the phone app's JSON API, ?lang=ru|en instead of /en/.
    path("api/v1/", include("api.urls")),
    # Uploaded public files (clergy photos, publication PDFs, gallery
    # pictures). django.conf.urls.static.static() serves them only with
    # DEBUG on, so with DJANGO_DEBUG=0 every one of them was a 404. The site
    # is small and Cloudflare caches these, so Django serves them itself.
    # Private files (PRIVATE_MEDIA_ROOT) are outside this folder and only go
    # out through views that check access.
    re_path(
        r"^%s(?P<path>.*)$" % settings.MEDIA_URL.lstrip("/"),
        serve,
        {"document_root": settings.MEDIA_ROOT},
    ),
    # ── payments ── machine endpoints (outside i18n): Apple Pay's domain
    # check (no language prefix, no trailing slash) and the pledges API.
    path(".well-known/apple-developer-merchantid-domain-association",
         payments_views.apple_pay_domain_association, name="apple_pay_domain_association"),
    path("payments/api/", include("payments.api_urls")),
]

urlpatterns += i18n_patterns(
    path("", include("core.urls")),
    path("schedule/", include("services.urls")),
    path("publications/", include("publications.urls")),
    path("building-project/", include("building.urls")),
    path("russian-school/", include("school.urls")),
    path("history/", include("history.urls")),
    path("newsletter/", include("newsletter.urls")),
    path("blog/", include("blog.urls")),
    path("sermons/", include("blog.sermon_urls")),
    path("commemorations/", include("commemorations.urls")),
    # Заявки на требы (/trebas/request/) и карточка гостя (/welcome/) —
    # приложение commemorations, своё пространство имён "requests".
    path("", include("commemorations.urls_requests")),
    path("ministries/", include("ministries.urls")),
    path("council/", include("council.urls")),
    # ── content ──
    path("news/", include("news.urls")),
    path("events/", include("events.urls")),
    path("gallery/", include("gallery.urls")),
    path("videos/", include("gallery.video_urls")),
    path("", include("payments.urls")),  # ── payments ── /donate/online/, /donate/pay/, /pledge/
    path("shop/", include("shop.urls")),  # ── payments ── the parish store
    prefix_default_language=False,
)
