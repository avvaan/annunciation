import json
import logging
import re

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import translation
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.generic import DetailView, ListView

from newsletter.email_utils import render_campaign_html, site_base_url

from .models import BlogPost
from .publish import PublishError, publish_post, token_is_valid

logger = logging.getLogger(__name__)

_HEAD_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)


class BlogListView(ListView):
    """/blog/ — parish posts and sent newsletters, newest first. Sermons
    have their own page and are left out here."""

    template_name = "blog/list.html"
    context_object_name = "posts"
    paginate_by = 10

    def get_queryset(self):
        return BlogPost.objects.published().posts()


class SermonListView(BlogListView):
    """/sermons/ — the Sunday sermons, newest first, in the blog's cards."""

    extra_context = {"sermons_page": True}

    def get_queryset(self):
        return BlogPost.objects.published().sermons()


class BlogPostDetailView(DetailView):
    template_name = "blog/post.html"
    context_object_name = "post"
    sermons_only = False

    def get_queryset(self):
        qs = BlogPost.objects.all()
        if self.sermons_only:
            qs = qs.sermons()
        return qs

    def get_object(self, queryset=None):
        post = super().get_object(queryset)
        # Staff may open a draft or a post dated ahead (the admin's "View on
        # site"); everyone else sees only what is live.
        if not post.is_live and not self.request.user.is_staff:
            raise Http404
        return post

    def get(self, request, *args, **kwargs):
        self.object = self.get_object()
        # A sermon lives at /sermons/<slug>/; an old /blog/ link still finds it.
        if self.object.is_sermon and not self.sermons_only:
            return redirect(self.object.get_absolute_url(), permanent=True)
        return self.render_to_response(self.get_context_data(object=self.object))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        post = self.object
        if not post.is_article:
            # A mailing is a whole e-mail document: shown in a sandboxed
            # frame, wrapped in the parish card exactly as it was sent. Its
            # per-recipient unsubscribe placeholder points at the sign-up
            # page here — there is no recipient on the web.
            with translation.override(settings.LANGUAGE_CODE):
                subscribe_url = reverse("newsletter:subscribe")
            base = site_base_url(self.request)
            html = render_campaign_html(
                post.html_content, base_url=base, unsubscribe_url=base + subscribe_url,
            )
            # Links in the letter open in a new tab, not inside the frame.
            context["email_html"] = _HEAD_RE.sub(
                lambda m: m.group(0) + '<base target="_blank">', html, count=1,
            )
        return context


class SermonDetailView(BlogPostDetailView):
    sermons_only = True


@csrf_exempt
@require_POST
def publish_api(request):
    """Create or update a bilingual article post — see blog/publish.py.

    Auth: `Authorization: Bearer <token>`; body: JSON. Idempotent per slug.
    """
    if not token_is_valid(request.headers.get("Authorization", "")):
        return JsonResponse({"ok": False, "error": "unauthorized"}, status=401)
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "body must be JSON"}, status=400)
    try:
        result = publish_post(data)
    except PublishError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    logger.info("Blog publish: %s %s (dry_run=%s)", result.action, result.post.slug, result.dry_run)
    status = 200 if result.dry_run or result.action == "updated" else 201
    return JsonResponse(result.as_json(site_base_url(request)), status=status)
