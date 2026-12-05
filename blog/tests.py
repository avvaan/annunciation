"""The blog: the publish API (ported from St Nina's tests, adapted to Russian
as the source language and to /en/ for English), the public pages and the
admin. No real network: requests.get is mocked."""
import hashlib
import json
import shutil
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from .models import BlogPost

TOKEN = "test-token-for-the-blog-publish-api"
TOKEN_SHA = hashlib.sha256(TOKEN.encode()).hexdigest()
URL = "/blog/api/publish/"
SLUG = "daily-gospel-2026-10-07"


def payload(**over):
    data = {
        "slug": SLUG,
        "title_ru": "Искушение в пустыне",
        "title_en": "The Temptation in the Wilderness",
        "excerpt_ru": "Не хлебом одним.",
        "excerpt_en": "Not by bread alone.",
        "body_ru": "<p>Русский <strong>текст</strong></p><script>alert(1)</script>",
        "body_en": "<p>English <strong>body</strong></p>",
        "published_at": "2026-10-07T07:00:00-04:00",
    }
    data.update(over)
    return data


class FakeResponse:
    def __init__(self, content=b"\xff\xd8\xff" + b"0" * 100, ctype="image/jpeg", status=200):
        self.content, self.status_code = content, status
        self.headers = {"Content-Type": ctype, "Content-Length": str(len(content))}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, n):
        yield self.content

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class MediaMixin:
    def setUp(self):
        super().setUp()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)

    def stored_files(self):
        return sorted(p.name for p in Path(self.media).rglob("*") if p.is_file())


@override_settings(BLOG_PUBLISH_TOKEN_SHA256=TOKEN_SHA, SITE_URL="https://example.org")
class PublishApiTests(MediaMixin, TestCase):
    def post(self, data, token=TOKEN):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        return self.client.post(URL, data=json.dumps(data), content_type="application/json", **headers)

    # ── auth ────────────────────────────────────────────────────────────
    def test_rejects_missing_and_wrong_token(self):
        self.assertEqual(self.post(payload(), token=None).status_code, 401)
        self.assertEqual(self.post(payload(), token="nope").status_code, 401)
        self.assertEqual(self.client.post(URL, data="{}", content_type="application/json",
                                          HTTP_AUTHORIZATION=f"Token {TOKEN}").status_code, 401)
        self.assertFalse(BlogPost.objects.exists())

    @override_settings(BLOG_PUBLISH_TOKEN_SHA256="")
    def test_blank_hash_disables_endpoint(self):
        self.assertEqual(self.post(payload()).status_code, 401)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(URL, HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 405)

    def test_api_has_no_english_twin(self):
        self.assertEqual(self.client.post("/en" + URL, data="{}", content_type="application/json",
                                          HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 404)

    def test_bad_payload(self):
        self.assertEqual(self.client.post(URL, data="not json", content_type="application/json",
                                          HTTP_AUTHORIZATION=f"Bearer {TOKEN}").status_code, 400)
        for bad in (payload(slug="Not A Slug"), payload(body_ru=""), payload(title_ru=""),
                    payload(image_url="file:///etc/passwd"), payload(published_at="yesterday"),
                    payload(title_ru=["list"])):
            with self.subTest(bad=bad):
                self.assertEqual(self.post(bad).status_code, 400)
        self.assertFalse(BlogPost.objects.exists())

    def test_english_is_optional(self):
        r = self.post(payload(title_en="", excerpt_en="", body_en=""))
        self.assertEqual(r.status_code, 201, r.content)
        post = BlogPost.objects.get()
        self.assertIsNone(post.title_en)
        self.assertIsNone(post.html_content_en)
        # The English page falls back to the Russian text.
        en = self.client.get(f"/en/blog/{SLUG}/")
        self.assertContains(en, "Искушение в пустыне")

    # ── dry run ─────────────────────────────────────────────────────────
    def test_dry_run_writes_nothing(self):
        with mock.patch("blog.publish.requests.get") as get:
            r = self.post(payload(dry_run=True, image_url="https://upload.wikimedia.org/x.jpg"))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["dry_run"])
        self.assertEqual(body["action"], "would_created")
        self.assertIsNone(body["id"])
        self.assertEqual(body["url_ru"], f"https://example.org/blog/{SLUG}/")
        self.assertEqual(body["url_en"], f"https://example.org/en/blog/{SLUG}/")
        self.assertFalse(BlogPost.objects.exists())
        get.assert_not_called()
        self.assertEqual(self.stored_files(), [])

    # ── create ──────────────────────────────────────────────────────────
    def test_create_bilingual_article(self):
        with mock.patch("blog.publish.requests.get", return_value=FakeResponse()):
            r = self.post(payload(image_url="https://upload.wikimedia.org/icon.jpg",
                                  image_credit='Икона, <a href="https://commons.wikimedia.org/">Commons</a>'
                                               "<img src=x onerror=alert(1)>"))
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual(body["action"], "created")
        self.assertEqual(body["url_ru"], f"https://example.org/blog/{SLUG}/")
        post = BlogPost.objects.get(pk=body["id"])
        self.assertTrue(post.is_article)
        self.assertEqual(post.title_ru, "Искушение в пустыне")
        self.assertEqual(post.title_en, "The Temptation in the Wilderness")
        self.assertNotIn("<script", post.html_content_ru)
        self.assertIn("<strong>текст</strong>", post.html_content_ru)
        self.assertNotIn("<img", post.image_credit)
        self.assertIn('href="https://commons.wikimedia.org/"', post.image_credit)
        # The picture is stored on the site, not hot-linked.
        self.assertTrue(post.featured_image.name.startswith(f"blog/featured/{SLUG}"))
        self.assertEqual(post.featured_image_url, "")
        self.assertEqual(post.featured_image_source_url, "https://upload.wikimedia.org/icon.jpg")
        self.assertEqual(body["featured_image_url"], "https://example.org" + post.featured_image.url)
        self.assertEqual(len(self.stored_files()), 1)

        # Rendered as an article in the site layout, in both languages.
        ru = self.client.get(f"/blog/{SLUG}/")
        self.assertContains(ru, "Русский <strong>текст</strong>", html=False)
        self.assertContains(ru, "Commons</a>")
        self.assertContains(ru, '/static/css/blog.css')
        self.assertNotContains(ru, "<iframe")
        en = self.client.get(f"/en/blog/{SLUG}/")
        self.assertContains(en, "The Temptation in the Wilderness")
        self.assertContains(en, "English <strong>body</strong>", html=False)
        self.assertNotContains(en, "Русский <strong>текст</strong>", html=False)
        listing = self.client.get("/blog/")
        self.assertContains(listing, "Не хлебом одним.")
        self.assertContains(listing, post.featured_image.url)

    def test_image_download_failure_falls_back_to_remote_url(self):
        with mock.patch("blog.publish.requests.get", return_value=FakeResponse(ctype="text/html")):
            r = self.post(payload(image_url="https://example.net/page"))
        self.assertEqual(r.status_code, 201)
        post = BlogPost.objects.get()
        self.assertFalse(post.featured_image)
        self.assertEqual(post.featured_image_url, "https://example.net/page")
        self.assertEqual(post.image_src, "https://example.net/page")
        self.assertIn("failed", " ".join(r.json()["notes"]))

    def test_oversized_image_falls_back(self):
        with override_settings(BLOG_PUBLISH_MAX_IMAGE_BYTES=10), \
                mock.patch("blog.publish.requests.get", return_value=FakeResponse()):
            self.post(payload(image_url="https://upload.wikimedia.org/big.jpg"))
        self.assertEqual(BlogPost.objects.get().featured_image_url, "https://upload.wikimedia.org/big.jpg")
        self.assertEqual(self.stored_files(), [])

    # ── idempotent update ───────────────────────────────────────────────
    def test_republish_updates_same_post_and_reuses_the_stored_image(self):
        img = "https://upload.wikimedia.org/icon.jpg"
        with mock.patch("blog.publish.requests.get", return_value=FakeResponse()) as get:
            first = self.post(payload(image_url=img)).json()
            r = self.post(payload(image_url=img, title_ru="Исправленный заголовок", body_en=""))
            self.assertEqual(get.call_count, 1)  # the stored copy is reused
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["action"], "updated")
        self.assertEqual(r.json()["id"], first["id"])
        self.assertIn("kept the stored copy", " ".join(r.json()["notes"]))
        self.assertEqual(BlogPost.objects.count(), 1)
        post = BlogPost.objects.get()
        self.assertEqual(post.title_ru, "Исправленный заголовок")
        self.assertIsNone(post.html_content_en)  # falls back to Russian
        with translation.override("en"):
            self.assertIn("Русский", post.html_content)
        self.assertEqual(len(self.stored_files()), 1)

    def test_new_image_replaces_the_old_file_and_none_removes_it(self):
        with mock.patch("blog.publish.requests.get", return_value=FakeResponse()) as get:
            self.post(payload(image_url="https://upload.wikimedia.org/one.jpg"))
            old = BlogPost.objects.get().featured_image.name
            self.post(payload(image_url="https://upload.wikimedia.org/two.jpg"))
            self.assertEqual(get.call_count, 2)
        post = BlogPost.objects.get()
        self.assertEqual(post.featured_image_source_url, "https://upload.wikimedia.org/two.jpg")
        self.assertEqual(len(self.stored_files()), 1)
        self.assertFalse((Path(self.media) / old).exists() and old != post.featured_image.name)

        self.post(payload())  # no image_url → the picture goes
        post.refresh_from_db()
        self.assertFalse(post.featured_image)
        self.assertEqual(post.featured_image_source_url, "")
        self.assertEqual(self.stored_files(), [])

    def test_refuses_to_overwrite_campaign_post(self):
        from newsletter.models import EmailCampaign
        campaign = EmailCampaign.objects.create(title="Сентябрь", subject="Сентябрь", html_content="<p>x</p>")
        BlogPost.objects.create(campaign=campaign, title="Сентябрь", slug=SLUG,
                                html_content="<p>mail</p>", body_format=BlogPost.FORMAT_EMAIL)
        self.assertEqual(self.post(payload()).status_code, 400)

    # ── sermons ─────────────────────────────────────────────────────────
    def test_category_defaults_to_post(self):
        r = self.post(payload())
        self.assertEqual(r.json()["category"], "post")
        self.assertEqual(BlogPost.objects.get().category, BlogPost.CATEGORY_POST)

    def test_bad_category_rejected(self):
        r = self.post(payload(category="homily"))
        self.assertEqual(r.status_code, 400)
        self.assertIn("category", r.json()["error"])

    def test_sermon_dry_run_accepts_category(self):
        r = self.post(payload(slug="sermon-2026-10-25", category="sermon", dry_run=True))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["action"], "would_created")
        self.assertEqual(body["category"], "sermon")
        self.assertEqual(body["url_ru"], "https://example.org/sermons/sermon-2026-10-25/")
        self.assertEqual(body["url_en"], "https://example.org/en/sermons/sermon-2026-10-25/")
        self.assertFalse(BlogPost.objects.exists())

    def test_sermon_has_its_own_page_and_stays_out_of_the_blog(self):
        self.post(payload())
        r = self.post(payload(slug="sermon-2026-10-25", category="sermon",
                              title_ru="О безумном богаче", title_en="On the Rich Fool"))
        self.assertEqual(r.status_code, 201, r.content)

        sermons = self.client.get("/sermons/")
        self.assertContains(sermons, "О безумном богаче")
        self.assertNotContains(sermons, "Искушение в пустыне")
        en = self.client.get("/en/sermons/")
        self.assertContains(en, "On the Rich Fool")
        self.assertContains(en, 'href="/en/sermons/sermon-2026-10-25/"')

        blog = self.client.get("/blog/")
        self.assertContains(blog, "Искушение в пустыне")
        self.assertNotContains(blog, "О безумном богаче")

        detail = self.client.get("/sermons/sermon-2026-10-25/")
        self.assertContains(detail, "О безумном богаче")
        self.assertContains(detail, 'href="/sermons/"')
        self.assertRedirects(self.client.get("/blog/sermon-2026-10-25/"),
                             "/sermons/sermon-2026-10-25/", status_code=301)
        self.assertRedirects(self.client.get("/en/blog/sermon-2026-10-25/"),
                             "/en/sermons/sermon-2026-10-25/", status_code=301)
        # A blog post is not reachable under /sermons/.
        self.assertEqual(self.client.get(f"/sermons/{SLUG}/").status_code, 404)


def make_post(**fields):
    defaults = dict(title="Запись", slug="zapis", html_content="<p>Текст</p>")
    defaults.update(fields)
    return BlogPost.objects.create(**defaults)


class PublicPagesTests(TestCase):
    def test_empty_pages(self):
        self.assertContains(self.client.get("/sermons/"), "Проповедей пока нет")
        self.assertContains(self.client.get("/blog/"), "Записей пока нет")
        self.assertContains(self.client.get("/blog/"), reverse("newsletter:subscribe"))

    def test_unpublished_and_future_posts_are_hidden_except_to_staff(self):
        make_post(slug="draft", title="Черновик", is_published=False)
        make_post(slug="future", title="Завтрашняя", published_at=timezone.now() + timedelta(days=1))
        make_post(slug="live", title="Сегодняшняя")
        listing = self.client.get("/blog/")
        self.assertContains(listing, "Сегодняшняя")
        self.assertNotContains(listing, "Черновик")
        self.assertNotContains(listing, "Завтрашняя")
        self.assertEqual(self.client.get("/blog/draft/").status_code, 404)
        self.assertEqual(self.client.get("/blog/future/").status_code, 404)

        staff = get_user_model().objects.create_user("editor", password="pw", is_staff=True)
        self.client.force_login(staff)
        preview = self.client.get("/blog/draft/")
        self.assertContains(preview, "Черновик")
        self.assertContains(preview, '<meta name="robots" content="noindex">')
        self.assertNotContains(self.client.get("/blog/"), "Черновик")  # the list stays public

    def test_pagination(self):
        now = timezone.now()
        for i in range(12):
            make_post(slug=f"post-{i}", title=f"Запись номер {i:02d}", published_at=now - timedelta(hours=i))
        first = self.client.get("/blog/")
        self.assertContains(first, "Запись номер 00")
        self.assertNotContains(first, "Запись номер 11")
        self.assertContains(first, '?page=2')
        second = self.client.get("/blog/?page=2")
        self.assertContains(second, "Запись номер 11")
        self.assertEqual(self.client.get("/blog/?page=9").status_code, 404)

    @override_settings(SITE_URL="https://example.org")
    def test_campaign_post_is_shown_framed_as_sent(self):
        make_post(slug="mail", title="Письмо", body_format=BlogPost.FORMAT_EMAIL,
                  html_content='<p>Текст письма</p><p><a href="{{unsubscribe_url}}">Отписаться</a></p>')
        r = self.client.get(reverse("blog:post", kwargs={"slug": "mail"}))
        self.assertContains(r, "<iframe")
        self.assertContains(r, 'sandbox="allow-same-origin allow-popups')
        srcdoc = r.context["email_html"]
        self.assertIn("Текст письма", srcdoc)
        self.assertIn('<base target="_blank">', srcdoc)
        self.assertNotIn("{{unsubscribe_url}}", srcdoc)
        self.assertIn("https://example.org/newsletter/", srcdoc)  # the sign-up page instead
        # Escaped into the attribute, not injected into the page.
        self.assertNotContains(r, "<p>Текст письма</p>", html=False)
        self.assertContains(r, "&lt;p&gt;Текст письма&lt;/p&gt;", html=False)

    def test_home_page_helpers(self):
        now = timezone.now()
        make_post(slug="s1", title="Проповедь первая", category=BlogPost.CATEGORY_SERMON,
                  published_at=now - timedelta(days=2))
        make_post(slug="s2", title="Проповедь вторая", category=BlogPost.CATEGORY_SERMON,
                  published_at=now - timedelta(days=1))
        make_post(slug="s3", title="Проповедь будущая", category=BlogPost.CATEGORY_SERMON,
                  published_at=now + timedelta(days=1))
        make_post(slug="p1", title="Новость")
        out = Template(
            "{% load blog_tags %}{% latest_sermons 5 as sermons %}{% latest_posts as posts %}"
            "{% for s in sermons %}[{{ s.title }}]{% endfor %}|{% for p in posts %}[{{ p.title }}]{% endfor %}"
        ).render(Context({}))
        self.assertEqual(out, "[Проповедь вторая][Проповедь первая]|[Новость]")


# The admin's pages use {% static %}; the manifest storage of production
# needs collectstatic, which tests do not run.
PLAIN_STATIC = override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})


@PLAIN_STATIC
class BlogAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin", "a@example.org", "pw"))

    def test_changelist_and_forms_render(self):
        post = make_post()
        self.assertEqual(self.client.get(reverse("admin:blog_blogpost_changelist")).status_code, 200)
        add = self.client.get(reverse("admin:blog_blogpost_add"))
        self.assertContains(add, "html_content_ru")
        self.assertContains(add, "html_content_en")
        change = self.client.get(reverse("admin:blog_blogpost_change", args=[post.pk]))
        self.assertEqual(change.status_code, 200)
        # Readable HTML source, not a rich-text editor.
        self.assertContains(change, "ui-monospace")
