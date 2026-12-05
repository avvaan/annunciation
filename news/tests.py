"""Новости: адреса из русских заголовков, публикация по дате, черновики."""

import shutil
import tempfile
from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from .home import latest_news
from .models import NewsPost
from .slugs import slugify_ru, unique_slug

MEDIA = tempfile.mkdtemp(prefix="news-tests-")

# The admin's templates use {% static %}, which the manifest storage of
# production cannot answer before collectstatic has run.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def png_upload(name="photo.png"):
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (4, 4), (40, 60, 120)).save(buf, "PNG")
    return SimpleUploadedFile(name, buf.getvalue(), "image/png")


def post(**kwargs):
    kwargs.setdefault("title", "Престольный праздник")
    kwargs.setdefault("content", "<p>Приглашаем всех на праздничную Литургию.</p>")
    return NewsPost.objects.create(**kwargs)


class SlugTests(TestCase):
    def test_a_russian_title_gets_a_readable_latin_address(self):
        self.assertEqual(slugify_ru("Пасха 2026"), "pasha-2026")
        self.assertEqual(slugify_ru("Рождество Христово"), "rozhdestvo-hristovo")
        self.assertEqual(slugify_ru("Choir rehearsal"), "choir-rehearsal")

    def test_the_slug_is_built_from_the_russian_title_and_kept_unique(self):
        a = post(title="Пасха 2026")
        b = post(title="Пасха 2026")
        self.assertEqual(a.slug, "pasha-2026")
        self.assertEqual(b.slug, "pasha-2026-2")

    def test_an_english_admin_session_still_gets_the_russian_slug(self):
        with translation.override("en"):
            p = NewsPost(title_ru="Великий пост", title_en="Great Lent", content="x")
            p.save()
        self.assertEqual(p.slug, "velikij-post")

    def test_a_title_of_symbols_alone_falls_back_to_a_word(self):
        self.assertEqual(post(title="!!!").slug, "news")

    def test_a_reserved_address_is_skipped(self):
        p = NewsPost(title="Upload")
        self.assertEqual(
            unique_slug(p, "Upload", reserved=("upload",), fallback="x"), "upload-2")

    def test_resaving_keeps_the_address(self):
        p = post(title="Трапеза")
        p.title = "Трапеза после Литургии"
        p.save()
        self.assertEqual(p.slug, "trapeza")


@override_settings(MEDIA_ROOT=MEDIA)
class NewsPageTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.live = post(title="Освящение колоколов", summary="Короткий анонс",
                         published_at=now - timedelta(days=1))
        self.older = post(title="Субботник", published_at=now - timedelta(days=9))
        self.draft = post(title="Ещё не готово", is_published=False)
        self.future = post(title="Будущая новость", published_at=now + timedelta(days=3))

    def test_the_list_shows_live_posts_newest_first(self):
        r = self.client.get(reverse("news:list"))
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("Освящение колоколов", body)
        self.assertIn("Короткий анонс", body)
        self.assertLess(body.index("Освящение колоколов"), body.index("Субботник"))
        self.assertNotIn("Ещё не готово", body)
        self.assertNotIn("Будущая новость", body)

    def test_the_list_without_posts_says_so(self):
        NewsPost.objects.all().delete()
        r = self.client.get(reverse("news:list"))
        self.assertContains(r, "Новостей пока нет")

    def test_the_list_is_paginated(self):
        for n in range(12):
            post(title=f"Объявление {n}")
        r = self.client.get(reverse("news:list"))
        self.assertEqual(len(r.context["posts"]), 10)
        self.assertContains(r, "?page=2")
        r2 = self.client.get(reverse("news:list"), {"page": 2})
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(r2.context["posts"]), 4)

    def test_the_detail_page_renders_with_other_news(self):
        r = self.client.get(self.live.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Приглашаем всех на праздничную Литургию.")
        self.assertContains(r, self.older.get_absolute_url())
        self.assertNotContains(r, "Черновик")

    def test_a_post_with_an_image_renders_it(self):
        p = post(title="С фотографией", image=png_upload())
        self.assertContains(self.client.get(reverse("news:list")), p.image.url)
        self.assertContains(self.client.get(p.get_absolute_url()), p.image.url)

    def test_drafts_and_scheduled_posts_have_no_public_page(self):
        self.assertEqual(self.client.get(self.draft.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(self.future.get_absolute_url()).status_code, 404)

    def test_staff_can_preview_a_draft(self):
        staff = get_user_model().objects.create_user("office", password="pw", is_staff=True)
        self.client.force_login(staff)
        r = self.client.get(self.draft.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Черновик")

    def test_the_english_version_is_reachable(self):
        self.addCleanup(translation.activate, "ru")
        NewsPost.objects.filter(pk=self.live.pk).update(title_en="Bells blessed")
        r = self.client.get("/en/news/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Bells blessed")
        self.assertEqual(self.client.get(f"/en/news/{self.live.slug}/").status_code, 200)

    def test_the_home_helper_returns_live_posts(self):
        self.assertEqual(latest_news(2), [self.live, self.older])


class NewsModelTests(TestCase):
    def test_the_excerpt_falls_back_to_the_text(self):
        p = post(content="<p>" + "слово " * 60 + "</p>")
        self.assertTrue(p.excerpt.startswith("слово слово"))
        self.assertLess(len(p.excerpt.split()), 45)
        self.assertEqual(post(summary="Анонс").excerpt, "Анонс")


@override_settings(STORAGES=PLAIN_STATIC)
class NewsAdminTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_superuser("root", "r@example.com", "pw")
        self.client.force_login(user)

    def test_the_admin_screens_open(self):
        p = post()
        for url in [reverse("admin:news_newspost_changelist"),
                    reverse("admin:news_newspost_add"),
                    reverse("admin:news_newspost_change", args=[p.pk])]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_a_post_can_be_added_in_both_languages(self):
        now = timezone.localtime()
        r = self.client.post(reverse("admin:news_newspost_add"), {
            "title_ru": "Крестный ход", "title_en": "Procession",
            "slug": "",
            "summary_ru": "", "summary_en": "",
            "content_ru": "<p>Текст</p>", "content_en": "<p>Text</p>",
            "author_ru": "", "author_en": "",
            "is_published": "on",
            "published_at_0": now.strftime("%d.%m.%Y"),
            "published_at_1": now.strftime("%H:%M:%S"),
        })
        self.assertEqual(r.status_code, 302, r.content.decode()[:3000])
        p = NewsPost.objects.get()
        self.assertEqual(p.title_ru, "Крестный ход")
        self.assertEqual(p.title_en, "Procession")
        self.assertEqual(p.slug, "krestnyj-hod")
