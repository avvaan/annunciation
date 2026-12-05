"""Фотогалерея и видео.

Перенесено из тестов St Nina (gallery/tests.py) и дополнено тем, чего там не
было: публичная загрузка с проверкой и защитой от ботов, альбомы служений,
помощники для главной. Ни один внешний сервис (ImageKit, Bunny Stream,
YouTube) здесь не вызывается — всё подменено.
"""
import datetime
import io
import shutil
import tempfile
import time
from io import BytesIO
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core import mail, signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from ministries.models import Ministry, MinistryPhoto

from . import bunny_stream, ratelimit
from .admin import VideoAdmin
from .forms import _TS_SALT, PublicPhotoUploadForm
from .home import banner_photos, featured_video, recent_photographs
from .models import Album, Photo, Video, VideoCategory
from .storage import ImageKitStorage, imagekit_transform

User = get_user_model()

MEDIA = tempfile.mkdtemp(prefix="gallery-tests-")

PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

IMAGEKIT_SETTINGS = dict(
    IMAGEKIT_PRIVATE_KEY="test-private-key",
    IMAGEKIT_URL_ENDPOINT="https://ik.imagekit.io/parish",
    IMAGEKIT_UPLOAD_FOLDER="/parish",
)

BUNNY_SETTINGS = dict(
    BUNNY_STREAM_LIBRARY_ID="4242",
    BUNNY_STREAM_API_KEY="secret-key",
    BUNNY_STREAM_CDN_HOSTNAME="vz-abcd1234-xyz.b-cdn.net",
)


def tearDownModule():
    shutil.rmtree(MEDIA, ignore_errors=True)


def png_bytes(colour=(180, 60, 40)):
    """A real (tiny) PNG — the upload field opens every file with Pillow."""
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (4, 4), colour).save(buf, "PNG")
    return buf.getvalue()


def png_upload(name="shot.png", colour=(180, 60, 40)):
    return SimpleUploadedFile(name, png_bytes(colour), "image/png")


def photo(album, approved=True, **kwargs):
    return Photo.objects.create(album=album, image=png_upload(), is_approved=approved, **kwargs)


# ══════════════════════════════════════════════════════════════════════════
#  ImageKit storage
# ══════════════════════════════════════════════════════════════════════════

@override_settings(**IMAGEKIT_SETTINGS)
class ImageKitStorageTests(TestCase):
    """`_open()` is what lets code read back an already-uploaded file —
    ImageKit has no private "fetch by path" API, so it downloads the file
    from its public CDN URL."""

    @patch("gallery.storage.requests.get")
    def test_open_downloads_file_from_its_public_url(self, mock_get):
        mock_resp = Mock()
        mock_resp.content = b"fake-image-bytes"
        mock_resp.raise_for_status = lambda: None
        mock_get.return_value = mock_resp

        f = ImageKitStorage().open("gallery/photos/foo_ab12.jpg")

        mock_get.assert_called_once_with(
            "https://ik.imagekit.io/parish/gallery/photos/foo_ab12.jpg", timeout=20)
        self.assertEqual(f.read(), b"fake-image-bytes")

    @patch("gallery.storage.requests.get")
    def test_open_raises_on_http_error(self, mock_get):
        mock_resp = Mock()
        mock_resp.raise_for_status = Mock(side_effect=Exception("404 Not Found"))
        mock_get.return_value = mock_resp
        with self.assertRaises(Exception):
            ImageKitStorage().open("gallery/photos/missing.jpg")

    def test_save_uploads_into_the_parish_folder_and_keeps_the_returned_path(self):
        client = Mock()
        client.files.upload.return_value = Mock(file_path="/parish/gallery/photos/a_x1.png")
        with patch("gallery.storage.get_imagekit_client", return_value=client):
            name = ImageKitStorage().save("gallery/photos/a.png", png_upload("a.png"))

        self.assertEqual(name, "parish/gallery/photos/a_x1.png")
        kwargs = client.files.upload.call_args.kwargs
        self.assertEqual(kwargs["folder"], "/parish/gallery/photos")
        self.assertEqual(kwargs["file_name"], "a.png")
        self.assertTrue(kwargs["use_unique_file_name"])
        self.assertEqual(ImageKitStorage().url(name),
                         "https://ik.imagekit.io/parish/parish/gallery/photos/a_x1.png")

    def test_transformations_apply_to_cdn_urls_only(self):
        self.assertEqual(
            imagekit_transform("https://ik.imagekit.io/parish/a.jpg", "w-800"),
            "https://ik.imagekit.io/parish/a.jpg?tr=w-800")
        self.assertEqual(imagekit_transform("/media/a.jpg", "w-800"), "/media/a.jpg")

    def test_without_keys_the_gallery_uses_local_storage(self):
        from django.core.files.storage import default_storage

        from .storage import gallery_storage
        with override_settings(IMAGEKIT_PRIVATE_KEY=""):
            self.assertIs(gallery_storage(), default_storage)
        self.assertIsInstance(gallery_storage(), ImageKitStorage)


# ══════════════════════════════════════════════════════════════════════════
#  Albums and photographs
# ══════════════════════════════════════════════════════════════════════════

@override_settings(MEDIA_ROOT=MEDIA)
class AlbumModelTests(TestCase):
    def test_the_slug_is_latin_and_cannot_take_the_upload_address(self):
        self.assertEqual(Album.objects.create(title="Пасха 2026").slug, "pasha-2026")
        self.assertEqual(Album.objects.create(title="Пасха 2026").slug, "pasha-2026-2")
        self.assertNotEqual(Album.objects.create(title="Upload").slug, "upload")

    def test_the_cover_is_never_a_photograph_waiting_for_approval(self):
        album = Album.objects.create(title="Трапеза")
        pending = photo(album, approved=False, order=0)
        self.assertFalse(album.get_cover())
        approved = photo(album, order=1)
        self.assertEqual(album.get_cover().name, approved.image.name)
        self.assertNotEqual(album.get_cover().name, pending.image.name)

    def test_the_public_list_hides_empty_and_unapproved_albums(self):
        live = Album.objects.create(title="Праздник")
        photo(live)
        photo(live, approved=False)
        waiting = Album.objects.create(title="Ждёт проверки")
        photo(waiting, approved=False)
        Album.objects.create(title="Пустой")
        hidden = Album.objects.create(title="Скрытый", is_active=False)
        photo(hidden)
        with_cover = Album.objects.create(title="С обложкой", cover_image=png_upload())

        public = list(Album.objects.public())
        self.assertEqual(set(public), {live, with_cover})
        self.assertEqual(next(a for a in public if a == live).live_count, 1)

    def test_a_ministry_album_and_its_mirrored_photos(self):
        m = Ministry.objects.create(name="Сестричество")
        album = Album.objects.create(title="Сестричество", ministry=m)
        self.assertEqual(m.gallery_album, album)

        mp = MinistryPhoto.objects.create(ministry=m, image=png_upload())
        mirror = photo(album, ministry_photo=mp)
        self.assertEqual(mp.gallery_photo, mirror)

        # The portal photo going takes its public copy with it…
        mp.delete()
        self.assertFalse(Photo.objects.filter(pk=mirror.pk).exists())
        # …but the album outlives the ministry, as an ordinary album.
        m.delete()
        album.refresh_from_db()
        self.assertIsNone(album.ministry)


@override_settings(MEDIA_ROOT=MEDIA)
class GalleryPageTests(TestCase):
    def setUp(self):
        self.album = Album.objects.create(title="Престольный праздник",
                                          description="Крестный ход и трапеза")
        self.shown = photo(self.album, caption="Крестный ход", uploader_name="Мария")
        photo(self.album, caption="Трапеза", uploader_name="Мария")
        photo(self.album, caption="Ещё на проверке", approved=False, uploader_name="Незнакомец")

    def test_the_album_list_renders(self):
        Album.objects.create(title="Пустой альбом")
        r = self.client.get(reverse("gallery:list"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Престольный праздник")
        self.assertContains(r, "Фотографий: 2")
        self.assertContains(r, self.album.get_absolute_url())
        self.assertNotContains(r, "Пустой альбом")
        self.assertContains(r, reverse("gallery:upload"))
        self.assertContains(r, reverse("videos:list"))

    def test_an_empty_gallery_says_so(self):
        Album.objects.all().delete()
        self.assertContains(self.client.get(reverse("gallery:list")), "Альбомов пока нет")

    def test_the_album_page_shows_approved_photographs_only(self):
        r = self.client.get(self.album.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Крестный ход и трапеза")
        self.assertContains(r, self.shown.image.url)
        self.assertContains(r, "data-lightbox")
        self.assertNotContains(r, "Ещё на проверке")
        # Contributors are credited once each, and nobody still unapproved.
        self.assertContains(r, "Фотографии прислали: Мария<")
        self.assertNotContains(r, "Незнакомец")
        self.assertContains(r, f"{reverse('gallery:upload')}?album={self.album.pk}")

    def test_a_ministry_album_does_not_invite_public_uploads(self):
        self.album.ministry = Ministry.objects.create(name="Хор")
        self.album.save()
        r = self.client.get(self.album.get_absolute_url())
        self.assertNotContains(r, f"?album={self.album.pk}")

    def test_a_hidden_album_has_no_page(self):
        self.album.is_active = False
        self.album.save()
        self.assertEqual(self.client.get(self.album.get_absolute_url()).status_code, 404)

    def test_the_english_version_is_reachable(self):
        self.addCleanup(translation.activate, "ru")
        Album.objects.filter(pk=self.album.pk).update(title_en="Feast day")
        r = self.client.get("/en/gallery/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Feast day")
        self.assertEqual(self.client.get(f"/en/gallery/{self.album.slug}/").status_code, 200)


@override_settings(MEDIA_ROOT=MEDIA)
class HomeHelperTests(TestCase):
    def test_banner_photos_are_the_approved_ticked_ones(self):
        album = Album.objects.create(title="Пасха")
        hero = photo(album, is_hero=True, caption="Пасхальная ночь")
        photo(album, is_hero=True, approved=False)
        photo(album)
        hidden = Album.objects.create(title="Скрытый", is_active=False)
        photo(hidden, is_hero=True)

        slides = banner_photos()
        self.assertEqual(len(slides), 1)
        self.assertEqual(slides[0]["url"], hero.banner_url)
        self.assertEqual(slides[0]["alt"], "Пасхальная ночь")
        self.assertEqual(slides[0]["href"], album.get_absolute_url())

    def test_recent_photographs_take_one_per_album(self):
        a = Album.objects.create(title="Первый")
        b = Album.objects.create(title="Второй")
        for _ in range(3):
            photo(a)
        photo(b)
        photo(b, approved=False)
        strip = recent_photographs()
        self.assertEqual([s["album"] for s in strip], ["Второй", "Первый"])

    def test_featured_video_falls_back_to_the_newest(self):
        self.assertIsNone(featured_video())
        plain = Video.objects.create(title="Литургия", video_url="https://youtu.be/aaaaaaaaaaa")
        self.assertEqual(featured_video(), plain)
        star = Video.objects.create(title="Пасха", is_featured=True,
                                    video_url="https://youtu.be/bbbbbbbbbbb")
        self.assertEqual(featured_video(), star)


# ══════════════════════════════════════════════════════════════════════════
#  Public photo upload
# ══════════════════════════════════════════════════════════════════════════

def fresh_ts(age=30):
    return signing.dumps(int(time.time()) - age, salt=_TS_SALT)


@override_settings(MEDIA_ROOT=MEDIA, OFFICE_EMAIL="office@example.com",
                   SITE_URL="https://parish.example.org")
class PublicUploadTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.url = reverse("gallery:upload")
        self.album = Album.objects.create(title="Приходская жизнь")

    def payload(self, **overrides):
        data = {
            "uploader_name": "Анна",
            "uploader_email": "anna@example.com",
            "album": self.album.pk,
            "new_album": "",
            "images": [png_upload("a.png"), png_upload("b.png")],
            "caption": "После Литургии",
            "website": "",
            "ts": fresh_ts(),
        }
        data.update(overrides)
        return data

    def test_the_page_renders_with_the_bot_screening(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "multiple")
        self.assertContains(r, 'name="website"')
        self.assertContains(r, 'name="ts"')
        self.assertContains(r, "noindex")

    def test_an_album_can_be_preselected(self):
        r = self.client.get(f"{self.url}?album={self.album.pk}")
        self.assertContains(r, f'<option value="{self.album.pk}" selected>')

    def test_photographs_wait_for_approval_and_the_office_is_told(self):
        r = self.client.post(self.url, self.payload())
        self.assertRedirects(r, reverse("gallery:upload_thanks"))

        photos = self.album.photos.all()
        self.assertEqual(photos.count(), 2)
        self.assertTrue(all(not p.is_approved for p in photos))
        self.assertTrue(all(p.uploader_name == "Анна" for p in photos))
        self.assertTrue(all(p.uploader_email == "anna@example.com" for p in photos))
        self.assertTrue(all(p.caption == "После Литургии" for p in photos))

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["office@example.com"])
        self.assertIn("2", message.subject)
        self.assertIn("https://parish.example.org/admin/gallery/photo/?is_approved__exact=0",
                      message.body)

        # Nothing of it is public yet.
        page = self.client.get(self.album.get_absolute_url())
        self.assertNotContains(page, photos[0].image.url)

        thanks = self.client.get(reverse("gallery:upload_thanks"))
        self.assertEqual(thanks.status_code, 200)

    def test_without_an_office_address_the_parish_email_is_used(self):
        from core.models import SiteSettings
        s = SiteSettings.get_solo()
        s.email = "parish@example.com"
        s.save()
        with override_settings(OFFICE_EMAIL=""):
            self.client.post(self.url, self.payload())
        self.assertEqual(mail.outbox[0].to, ["parish@example.com"])

    def test_a_failing_mail_server_does_not_lose_the_photographs(self):
        with patch("gallery.views.send_mail", side_effect=OSError("smtp down")), \
             self.assertLogs("gallery.views", "WARNING"):
            r = self.client.post(self.url, self.payload())
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Photo.objects.count(), 2)

    def test_a_new_album_named_by_a_visitor_is_created_hidden(self):
        self.client.post(self.url, self.payload(album="", new_album="Масленица 2026"))
        album = Album.objects.get(title_ru="Масленица 2026")
        self.assertFalse(album.is_active)
        self.assertEqual(album.photos.count(), 2)
        self.assertNotContains(self.client.get(reverse("gallery:list")), "Масленица 2026")

    def test_from_the_english_page_the_new_album_still_gets_its_russian_name(self):
        self.addCleanup(translation.activate, "ru")
        self.client.post("/en" + self.url, self.payload(album="", new_album="Theophany"))
        album = Album.objects.get(title_ru="Theophany")
        self.assertFalse(album.is_active)

    def test_the_honeypot_refuses_a_bot(self):
        r = self.client.post(self.url, self.payload(website="http://spam.example"))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Photo.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_form_sent_too_fast_is_refused(self):
        r = self.client.post(self.url, self.payload(ts=fresh_ts(age=0)))
        self.assertContains(r, "слишком быстро")
        self.assertEqual(Photo.objects.count(), 0)

    def test_a_forged_or_missing_timestamp_is_refused(self):
        for ts in ("", "12345", signing.dumps(0, salt="other")):
            with self.subTest(ts=ts):
                r = self.client.post(self.url, self.payload(ts=ts))
                self.assertContains(r, "Не удалось проверить форму")
        self.assertEqual(Photo.objects.count(), 0)

    def test_a_page_left_open_too_long_is_refused(self):
        with patch("django.core.signing.time.time", return_value=time.time() - 13 * 3600):
            stale = signing.dumps(int(time.time()) - 13 * 3600, salt=_TS_SALT)
        r = self.client.post(self.url, self.payload(ts=stale))
        self.assertContains(r, "слишком долго")
        self.assertEqual(Photo.objects.count(), 0)

    def test_an_album_or_a_new_name_is_required_but_not_both(self):
        r = self.client.post(self.url, self.payload(album=""))
        self.assertContains(r, "Выберите альбом или назовите новый.")
        r = self.client.post(self.url, self.payload(new_album="Другой"))
        self.assertContains(r, "не то и другое сразу")
        self.assertEqual(Photo.objects.count(), 0)

    def test_ministry_and_hidden_albums_are_not_offered(self):
        ministry_album = Album.objects.create(
            title="Хор", ministry=Ministry.objects.create(name="Хор"))
        hidden = Album.objects.create(title="Скрытый", is_active=False)
        choices = PublicPhotoUploadForm().fields["album"].queryset
        self.assertNotIn(ministry_album, choices)
        self.assertNotIn(hidden, choices)
        r = self.client.post(self.url, self.payload(album=ministry_album.pk))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Photo.objects.count(), 0)

    def test_a_file_that_is_not_a_photograph_is_refused_by_name(self):
        r = self.client.post(self.url, self.payload(images=[
            png_upload("good.png"),
            SimpleUploadedFile("notes.pdf", b"%PDF-1.4 not an image", "application/pdf"),
        ]))
        self.assertContains(r, "notes.pdf")
        self.assertEqual(Photo.objects.count(), 0)

    def test_more_than_twenty_files_at_once_are_refused(self):
        r = self.client.post(self.url, self.payload(
            images=[png_upload(f"{n}.png") for n in range(21)]))
        self.assertContains(r, "Не больше 20 фотографий")
        self.assertEqual(Photo.objects.count(), 0)

    def test_one_address_is_limited_per_hour(self):
        for _ in range(ratelimit.UPLOADS_PER_HOUR):
            r = self.client.post(self.url, self.payload())
            self.assertEqual(r.status_code, 302)
        r = self.client.post(self.url, self.payload())
        self.assertEqual(r.status_code, 429)
        self.assertEqual(Photo.objects.count(), 2 * ratelimit.UPLOADS_PER_HOUR)
        # A visitor at another address is not held up.
        r = self.client.post(self.url, self.payload(), REMOTE_ADDR="203.0.113.9")
        self.assertEqual(r.status_code, 302)


class RateLimitAddressTests(TestCase):
    def request(self, remote, cf=None):
        meta = {"REMOTE_ADDR": remote}
        if cf:
            meta["HTTP_CF_CONNECTING_IP"] = cf
        return RequestFactory().post("/", **meta)

    def test_behind_our_own_tunnel_the_cloudflare_address_counts(self):
        self.assertEqual(ratelimit.bucket(self.request("172.18.0.5", "198.51.100.7")),
                         "198.51.100.7")

    def test_a_public_peer_cannot_choose_its_own_bucket(self):
        # (The documentation ranges count as private to `ipaddress`, so a
        # public resolver's address stands in for a visitor here.)
        self.assertEqual(ratelimit.bucket(self.request("8.8.8.8", "198.51.100.7")),
                         "8.8.8.8")

    def test_ipv6_visitors_are_counted_per_network(self):
        a = ratelimit.bucket(self.request("127.0.0.1", "2001:db8:1:2::1"))
        b = ratelimit.bucket(self.request("127.0.0.1", "2001:db8:1:2:ffff::9"))
        self.assertEqual(a, b)
        self.assertEqual(a, "2001:db8:1:2::/64")


# ══════════════════════════════════════════════════════════════════════════
#  Adding many photographs at once, from the admin
# ══════════════════════════════════════════════════════════════════════════

@override_settings(MEDIA_ROOT=MEDIA, STORAGES=PLAIN_STATIC)
class BulkPhotoUploadTests(TestCase):

    def setUp(self):
        self.staff = User.objects.create_superuser("office", "o@example.com", "pw")
        self.client.force_login(self.staff)
        self.url = reverse("admin:gallery_photo_bulk_upload")

    def test_the_photos_page_offers_the_batch_upload(self):
        resp = self.client.get(reverse("admin:gallery_photo_changelist"))
        self.assertContains(resp, self.url)
        self.assertContains(resp, "Загрузить фотографии пачкой")

    def test_the_page_renders(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        # One picker that takes several files, not one file at a time.
        self.assertContains(resp, "multiple")

    def test_several_photographs_land_in_the_chosen_album(self):
        album = Album.objects.create(title="Пасха 2026")

        resp = self.client.post(self.url, {
            "album": album.pk,
            "images": [png_upload("a.png"), png_upload("b.png"), png_upload("c.png")],
            "caption": "Пасхальная ночь",
            "is_approved": "on",
        })

        self.assertEqual(resp.status_code, 302)
        photos = album.photos.all()
        self.assertEqual(photos.count(), 3)
        self.assertTrue(all(p.is_approved for p in photos))
        self.assertTrue(all(p.caption == "Пасхальная ночь" for p in photos))
        self.assertTrue(all(p.uploaded_by == self.staff for p in photos))

    def test_a_new_album_can_be_started_in_the_same_step(self):
        self.client.post(self.url, {
            "new_album": "Крещение 2026",
            "images": [png_upload()],
            "is_approved": "on",
        })
        album = Album.objects.get(title_ru="Крещение 2026")
        self.assertEqual(album.photos.count(), 1)
        self.assertEqual(album.slug, "kreshenie-2026")

    def test_an_album_written_while_english_is_active_is_still_named(self):
        # The nameless-album bug: written under English this would fill
        # title_en and leave title_ru — what every page falls back to — empty.
        translation.activate("en")
        try:
            self.client.post(self.url, {
                "new_album": "Крещение 2026",
                "images": [png_upload()],
            })
        finally:
            translation.activate("ru")

        album = Album.objects.get()
        self.assertEqual(album.title_ru, "Крещение 2026")
        self.assertEqual(album.title, "Крещение 2026")

    def test_unticking_publish_leaves_them_waiting_for_approval(self):
        album = Album.objects.create(title="Приходская жизнь")
        self.client.post(self.url, {
            "album": album.pk,
            "images": [png_upload(), png_upload()],
        })
        self.assertEqual(album.photos.filter(is_approved=False).count(), 2)

    def test_an_album_must_be_chosen_or_named(self):
        resp = self.client.post(self.url, {"images": [png_upload()]})
        self.assertContains(resp, "Выберите альбом или назовите новый.")
        self.assertEqual(Photo.objects.count(), 0)

    def test_naming_a_new_album_and_choosing_one_is_refused(self):
        album = Album.objects.create(title="Приходская жизнь")
        resp = self.client.post(self.url, {
            "album": album.pk, "new_album": "Другой",
            "images": [png_upload()],
        })
        self.assertContains(resp, "не то и другое сразу")
        self.assertEqual(Photo.objects.count(), 0)

    def test_a_file_that_is_not_a_photograph_is_refused_by_name(self):
        """And nothing at all is saved — a batch is all or nothing, so the
        office never has to work out which of forty went in."""
        album = Album.objects.create(title="Приходская жизнь")
        resp = self.client.post(self.url, {
            "album": album.pk,
            "images": [png_upload("good.png"),
                       SimpleUploadedFile("notes.pdf", b"%PDF-1.4 not an image",
                                          "application/pdf")],
        })
        self.assertContains(resp, "notes.pdf")
        self.assertEqual(Photo.objects.count(), 0)

    def test_an_oversized_photograph_is_refused_by_name(self):
        album = Album.objects.create(title="Приходская жизнь")
        big = SimpleUploadedFile("huge.png", b"x" * (26 * 1024 * 1024), "image/png")
        resp = self.client.post(self.url, {"album": album.pk, "images": [big]})
        self.assertContains(resp, "huge.png")
        self.assertContains(resp, "25 МБ")
        self.assertEqual(Photo.objects.count(), 0)

    def test_an_album_can_be_pre_selected_from_its_own_page(self):
        album = Album.objects.create(title="Пасха 2026")
        resp = self.client.get(f"{self.url}?album={album.pk}")
        self.assertContains(resp, f'<option value="{album.pk}" selected>', html=False)

    def test_the_albums_page_links_straight_to_the_upload_for_that_album(self):
        album = Album.objects.create(title="Пасха 2026")
        resp = self.client.get(reverse("admin:gallery_album_changelist"))
        self.assertContains(resp, f"{self.url}?album={album.pk}")

    def test_a_signed_out_visitor_cannot_reach_it(self):
        self.client.logout()
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/admin/login/", resp["Location"])


@override_settings(MEDIA_ROOT=MEDIA, STORAGES=PLAIN_STATIC)
class PhotoModerationAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("root", "r@example.com", "pw"))
        self.album = Album.objects.create(title="Праздник")

    def test_the_admin_screens_open(self):
        p = photo(self.album, approved=False)
        for url in [reverse("admin:gallery_album_changelist"),
                    reverse("admin:gallery_album_add"),
                    reverse("admin:gallery_album_change", args=[self.album.pk]),
                    reverse("admin:gallery_photo_changelist"),
                    reverse("admin:gallery_photo_changelist") + "?is_approved__exact=0",
                    reverse("admin:gallery_photo_change", args=[p.pk])]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_the_approve_action_publishes_the_selection(self):
        a, b = photo(self.album, approved=False), photo(self.album, approved=False)
        self.client.post(reverse("admin:gallery_photo_changelist"), {
            "action": "approve_photos", "_selected_action": [a.pk, b.pk],
        })
        self.assertEqual(self.album.photos.filter(is_approved=True).count(), 2)

    def test_an_album_can_be_added_in_both_languages(self):
        r = self.client.post(reverse("admin:gallery_album_add"), {
            "title_ru": "Рождество", "title_en": "Nativity", "slug": "rozhdestvo",
            "description_ru": "", "description_en": "",
            "order": "0", "is_active": "on",
            "photos-TOTAL_FORMS": "0", "photos-INITIAL_FORMS": "0",
            "photos-MIN_NUM_FORMS": "0", "photos-MAX_NUM_FORMS": "1000",
        })
        self.assertEqual(r.status_code, 302, r.content.decode()[:3000])
        album = Album.objects.get(slug="rozhdestvo")
        self.assertEqual(album.title_en, "Nativity")


# ══════════════════════════════════════════════════════════════════════════
#  Videos
# ══════════════════════════════════════════════════════════════════════════

class VideoLinkParsingTests(TestCase):
    """Whatever the office pastes out of the browser bar has to work — the
    watch URL, the share URL, a live stream, a Short."""

    def _video(self, url):
        return Video(title="Литургия", video_url=url)

    def test_youtube_watch_share_embed_live_and_short_forms(self):
        for url in [
            "https://www.youtube.com/watch?v=4kenzZeVgEs",
            "https://www.youtube.com/watch?v=4kenzZeVgEs&list=PLabc&index=2",
            "https://youtu.be/4kenzZeVgEs",
            "https://youtu.be/4kenzZeVgEs?t=30",
            "https://www.youtube.com/embed/4kenzZeVgEs",
            "https://www.youtube.com/live/4kenzZeVgEs",
            "https://www.youtube.com/shorts/4kenzZeVgEs",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self._video(url).youtube_id, "4kenzZeVgEs")

    def test_youtube_embed_and_thumbnails(self):
        v = self._video("https://youtu.be/4kenzZeVgEs")
        self.assertEqual(v.embed_url, "https://www.youtube-nocookie.com/embed/4kenzZeVgEs")
        # hqdefault exists for every video; maxresdefault does not, so the grid
        # uses the safe one and the big player falls back in JS.
        self.assertIn("hqdefault", v.thumb_url)
        self.assertIn("maxresdefault", v.poster_url)
        self.assertEqual(v.source, "youtube")

    def test_vimeo_forms(self):
        for url in ["https://vimeo.com/123456789",
                    "https://vimeo.com/123456789?share=copy",
                    "https://player.vimeo.com/video/123456789"]:
            with self.subTest(url=url):
                v = self._video(url)
                self.assertEqual(v.vimeo_id, "123456789")
                self.assertEqual(v.embed_url, "https://player.vimeo.com/video/123456789")

    def test_a_link_we_cannot_embed_yields_nothing(self):
        v = self._video("https://example.com/liturgy.mp4")
        self.assertEqual(v.youtube_id, "")
        self.assertEqual(v.vimeo_id, "")
        self.assertEqual(v.embed_url, "")


class VideoModelTests(TestCase):
    def test_slug_is_built_from_the_russian_title_and_kept_unique(self):
        a = Video.objects.create(title="Божественная Литургия",
                                 video_url="https://youtu.be/aaaaaaaaaaa")
        b = Video.objects.create(title="Божественная Литургия",
                                 video_url="https://youtu.be/bbbbbbbbbbb")
        self.assertEqual(a.slug, "bozhestvennaya-liturgiya")
        self.assertEqual(b.slug, "bozhestvennaya-liturgiya-2")

    def test_a_video_needs_a_link_or_a_file(self):
        with self.assertRaises(ValidationError):
            Video(title="Нечего показать").clean()
        Video(title="Хорошо", video_url="https://youtu.be/aaaaaaaaaaa").clean()

    def test_an_unplayable_link_is_rejected_with_a_useful_message(self):
        with self.assertRaises(ValidationError) as ctx:
            Video(title="Dropbox", video_url="https://example.com/x.mp4").clean()
        self.assertIn("video_url", ctx.exception.message_dict)

    @override_settings(**BUNNY_SETTINGS)
    def test_a_stream_hosted_video_derives_every_url_from_its_guid(self):
        v = Video(title="Всенощная", bunny_video_guid="guid-1")
        self.assertEqual(v.source, "bunny")
        self.assertEqual(v.embed_url, "https://iframe.mediadelivery.net/embed/4242/guid-1")
        self.assertEqual(v.thumb_url, "https://vz-abcd1234-xyz.b-cdn.net/guid-1/thumbnail.jpg")
        self.assertEqual(v.hls_url, "https://vz-abcd1234-xyz.b-cdn.net/guid-1/playlist.m3u8")
        # Nothing of ours is served directly once Stream holds the file.
        self.assertEqual(v.file_url, "")

    def test_published_and_featured_querysets(self):
        hidden = Video.objects.create(title="Черновик", is_published=False,
                                      video_url="https://youtu.be/aaaaaaaaaaa")
        plain = Video.objects.create(title="Обычное", video_url="https://youtu.be/bbbbbbbbbbb")
        star = Video.objects.create(title="Главное", is_featured=True,
                                    video_url="https://youtu.be/ccccccccccc")
        self.assertNotIn(hidden, Video.objects.published())
        self.assertEqual(Video.objects.featured().first(), star)
        star.delete()
        # With nothing featured, the panels still get the newest video.
        self.assertEqual(Video.objects.featured().first(), plain)

    @override_settings(**BUNNY_SETTINGS)
    def test_deleting_a_video_removes_its_stream_copy(self):
        v = Video.objects.create(title="Всенощная", bunny_video_guid="guid-7")
        with patch("gallery.bunny_stream.delete_video") as delete:
            Video.objects.filter(pk=v.pk).delete()      # the admin's bulk delete path
        delete.assert_called_once_with("guid-7")


@override_settings(**BUNNY_SETTINGS)
class BunnyStreamTests(TestCase):
    def test_a_pasted_full_url_in_the_hostname_setting_is_tolerated(self):
        with override_settings(BUNNY_STREAM_CDN_HOSTNAME="https://vz-1.b-cdn.net/"):
            self.assertEqual(bunny_stream.thumbnail_url("g"),
                             "https://vz-1.b-cdn.net/g/thumbnail.jpg")

    def test_upload_creates_the_video_then_puts_the_bytes(self):
        create = Mock(status_code=200, json=lambda: {"guid": "new-guid"})
        put = Mock(status_code=200)
        with patch("requests.post", return_value=create) as post, \
             patch("requests.put", return_value=put) as put_call:
            guid = bunny_stream.create_and_upload(io.BytesIO(b"movie"), title="Всенощная")

        self.assertEqual(guid, "new-guid")
        self.assertEqual(post.call_args.args[0],
                         "https://video.bunnycdn.com/library/4242/videos")
        self.assertEqual(post.call_args.kwargs["headers"]["AccessKey"], "secret-key")
        self.assertEqual(put_call.call_args.args[0],
                         "https://video.bunnycdn.com/library/4242/videos/new-guid")
        self.assertEqual(put_call.call_args.kwargs["data"], b"movie")

    def test_a_failed_upload_removes_the_half_created_video(self):
        create = Mock(status_code=200, json=lambda: {"guid": "new-guid"})
        put = Mock(status_code=500, text="boom")
        with patch("requests.post", return_value=create), \
             patch("requests.put", return_value=put), \
             patch("requests.delete") as delete, \
             self.assertLogs("gallery.bunny_stream", "ERROR"):
            with self.assertRaises(RuntimeError):
                bunny_stream.create_and_upload(io.BytesIO(b"movie"))
        delete.assert_called_once()

    def test_nothing_is_uploaded_without_keys(self):
        with override_settings(BUNNY_STREAM_API_KEY=""):
            self.assertFalse(bunny_stream.is_configured())
            with self.assertRaises(RuntimeError):
                bunny_stream.create_and_upload(io.BytesIO(b"x"))
            with patch("requests.delete") as delete:
                bunny_stream.delete_video("guid")
            delete.assert_not_called()


@override_settings(MEDIA_ROOT=MEDIA)
class VideoAdminUploadTests(TestCase):
    """The upload is routed in `save_model`, before Django writes the
    FileField — that is what keeps a whole service off our own disk."""

    def setUp(self):
        self.admin = VideoAdmin(Video, admin.site)
        self.factory = RequestFactory()

    def _request(self):
        request = self.factory.post("/admin/gallery/video/add/")
        request.user = User.objects.create_superuser("root", "r@example.com", "pw")
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def _form(self, upload):
        return Mock(cleaned_data={"video_file": upload})

    @override_settings(**BUNNY_SETTINGS)
    def test_an_uploaded_file_goes_to_stream_and_is_not_stored_here(self):
        upload = SimpleUploadedFile("liturgy.mp4", b"bytes", content_type="video/mp4")
        video = Video(title="Литургия", video_file=upload)

        with patch("gallery.bunny_stream.create_and_upload", return_value="guid-9") as up:
            self.admin.save_model(self._request(), video, self._form(upload), False)

        up.assert_called_once()
        self.assertIn("Литургия", up.call_args.kwargs["title"])
        self.assertEqual(video.bunny_video_guid, "guid-9")
        self.assertFalse(video.video_file)
        self.assertEqual(Video.objects.get(pk=video.pk).bunny_video_guid, "guid-9")

    @override_settings(**BUNNY_SETTINGS)
    def test_replacing_the_file_removes_the_previous_stream_copy(self):
        upload = SimpleUploadedFile("new.mp4", b"bytes", content_type="video/mp4")
        video = Video.objects.create(title="Литургия", bunny_video_guid="old-guid")
        video.video_file = upload

        with patch("gallery.bunny_stream.create_and_upload", return_value="new-guid"), \
             patch("gallery.bunny_stream.delete_video") as delete:
            self.admin.save_model(self._request(), video, self._form(upload), True)

        delete.assert_called_once_with("old-guid")

    @override_settings(**BUNNY_SETTINGS)
    def test_a_failed_upload_keeps_the_file_rather_than_losing_the_video(self):
        upload = SimpleUploadedFile("liturgy.mp4", b"bytes", content_type="video/mp4")
        video = Video(title="Литургия", video_file=upload)

        with patch("gallery.bunny_stream.create_and_upload",
                   side_effect=RuntimeError("Bunny is down")):
            self.admin.save_model(self._request(), video, self._form(upload), False)

        self.assertEqual(video.bunny_video_guid, "")
        self.assertTrue(Video.objects.get(pk=video.pk).video_file)

    def test_without_keys_the_file_is_simply_stored(self):
        upload = SimpleUploadedFile("clip.mp4", b"bytes", content_type="video/mp4")
        video = Video(title="Ролик", video_file=upload)

        with patch("gallery.bunny_stream.create_and_upload") as up:
            self.admin.save_model(self._request(), video, self._form(upload), False)

        up.assert_not_called()
        saved = Video.objects.get(pk=video.pk)
        self.assertTrue(saved.video_file)
        self.assertEqual(saved.source, "file")
        self.assertTrue(saved.file_url)


@override_settings(STORAGES=PLAIN_STATIC)
class VideoAdminScreenTests(TestCase):
    """modeltranslation rewrites the admin form's fields (title → title_ru /
    title_en), which is exactly where a hand-written fieldset list tends to
    break — so open the real screens and post to them."""

    def setUp(self):
        self.client.force_login(User.objects.create_superuser("root", "r@example.com", "pw"))
        self.category = VideoCategory.objects.get(slug="choir")

    def test_the_admin_screens_open(self):
        video = Video.objects.create(title="Херувимская",
                                     video_url="https://youtu.be/4kenzZeVgEs")
        for url in ["/admin/gallery/video/",
                    "/admin/gallery/video/add/",
                    f"/admin/gallery/video/{video.pk}/change/",
                    "/admin/gallery/videocategory/",
                    "/admin/gallery/videocategory/add/"]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_a_video_can_be_added_in_both_languages(self):
        r = self.client.post("/admin/gallery/video/add/", {
            "title_ru": "Вечерня", "title_en": "Vespers", "slug": "vechernya",
            "description_ru": "", "description_en": "",
            "video_url": "https://youtu.be/aaaaaaaaaaa",
            "category": self.category.pk, "spoken_language": "ru",
            "order": "0", "is_published": "on",
        })
        self.assertEqual(r.status_code, 302, r.content.decode()[:3000])
        video = Video.objects.get(slug="vechernya")
        self.assertEqual(video.title_ru, "Вечерня")
        self.assertEqual(video.title_en, "Vespers")

    def test_a_video_with_neither_link_nor_file_is_refused(self):
        r = self.client.post("/admin/gallery/video/add/", {
            "title_ru": "Ничего", "title_en": "", "slug": "nichego",
            "description_ru": "", "description_en": "",
            "video_url": "", "spoken_language": "ru", "order": "0",
        })
        self.assertFalse(Video.objects.filter(slug="nichego").exists())
        self.assertContains(r, "Укажите ссылку на YouTube или Vimeo — или загрузите файл.")


class VideoPageTests(TestCase):
    def setUp(self):
        self.services = VideoCategory.objects.get(slug="services")
        self.choir = VideoCategory.objects.get(slug="choir")
        # Deliberately odd titles, so they cannot be confused with page chrome.
        self.liturgy = Video.objects.create(
            title="Пасхальная утреня 2026", category=self.services, is_featured=True,
            video_url="https://youtu.be/4kenzZeVgEs")
        self.hymn = Video.objects.create(
            title="Херувимская песнь", category=self.choir,
            video_url="https://youtu.be/hhhhhhhhhhh")
        self.draft = Video.objects.create(
            title="Ещё не готово", is_published=False,
            video_url="https://youtu.be/ddddddddddd")

    def test_the_list_page_shows_published_videos_only(self):
        r = self.client.get(reverse("videos:list"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Пасхальная утреня 2026")
        self.assertContains(r, "Херувимская песнь")
        self.assertNotContains(r, "Ещё не готово")
        # The player is a poster until pressed: nothing loads from YouTube.
        self.assertNotContains(r, "<iframe")
        self.assertContains(r, "youtube-nocookie.com/embed/4kenzZeVgEs")

    def test_the_category_tabs_filter(self):
        r = self.client.get(reverse("videos:list"), {"category": "choir"})
        self.assertContains(r, "Херувимская песнь")
        self.assertNotContains(r, "Пасхальная утреня 2026")

    def test_an_empty_category_gets_no_tab(self):
        r = self.client.get(reverse("videos:list"))
        self.assertContains(r, "?category=choir")
        self.assertNotContains(r, "?category=sermons")

    def test_an_empty_section_says_so(self):
        Video.objects.all().delete()
        self.assertContains(self.client.get(reverse("videos:list")), "Видео пока нет")

    def test_the_detail_page_embeds_the_player_and_lists_the_rest(self):
        other = Video.objects.create(title="Вечерня", category=self.services,
                                     video_url="https://youtu.be/vvvvvvvvvvv")
        r = self.client.get(self.liturgy.get_absolute_url())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "youtube-nocookie.com/embed/4kenzZeVgEs")
        self.assertContains(r, other.title)          # same category → related
        self.assertContains(r, "VideoObject")        # structured data for search

    def test_a_file_video_plays_in_a_video_element(self):
        with override_settings(**BUNNY_SETTINGS):
            v = Video.objects.create(title="Всенощная", bunny_video_guid="guid-3")
            r = self.client.get(v.get_absolute_url())
        self.assertContains(r, "iframe.mediadelivery.net/embed/4242/guid-3")

    def test_an_unpublished_video_has_no_page(self):
        self.assertEqual(self.client.get(self.draft.get_absolute_url()).status_code, 404)

    def test_the_pages_let_youtube_see_the_embedding_site(self):
        # Referrer-Policy: same-origin strips the Referer from the YouTube
        # iframe request, and YouTube then refuses to play ("Error 153").
        for url in (reverse("videos:list"), self.liturgy.get_absolute_url()):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url)["Referrer-Policy"],
                                 "strict-origin-when-cross-origin")

    def test_the_section_is_reachable_in_english(self):
        self.addCleanup(translation.activate, "ru")
        r = self.client.get("/en" + reverse("videos:list"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "/en/videos/")


class SeedVideoCategoriesTests(TestCase):
    def test_the_migration_has_already_made_the_shelves(self):
        self.assertEqual(
            set(VideoCategory.objects.values_list("slug", flat=True)),
            {"services", "sermons", "choir", "parish-life", "talks", "lectures"})

    def test_the_command_fills_gaps_in_both_languages_and_can_be_re_run(self):
        VideoCategory.objects.filter(slug="choir").delete()
        VideoCategory.objects.filter(slug="talks").update(title_ru="Беседы (правка)")

        call_command("seed_video_categories", verbosity=0)
        call_command("seed_video_categories", verbosity=0)

        self.assertEqual(VideoCategory.objects.count(), 6)
        choir = VideoCategory.objects.get(slug="choir")
        self.assertEqual(choir.title_ru, "Хор")
        self.assertEqual(choir.title_en, "Choir")
        # An edit made in the admin survives.
        self.assertEqual(VideoCategory.objects.get(slug="talks").title_ru, "Беседы (правка)")
        # No video is seeded.
        self.assertEqual(Video.objects.count(), 0)


class TalksPageTests(TestCase):
    """/videos/talks/ — the talks and Bible studies, and the lectures."""

    def setUp(self):
        self.talks = VideoCategory.objects.get(slug="talks")
        self.lectures = VideoCategory.objects.get(slug="lectures")
        self.newer = Video.objects.create(
            title="Беседа о Символе веры", title_en="On the Creed",
            category=self.talks, spoken_language="ru",
            recorded_on=datetime.date(2026, 10, 9),
            video_url="https://youtu.be/gukE2gDpSG0")
        self.older = Video.objects.create(
            title="Евангелие от Луки, глава 1", category=self.talks, spoken_language="en",
            recorded_on=datetime.date(2026, 1, 20),
            video_url="https://youtu.be/7K1-P0FipEg")
        self.lecture = Video.objects.create(
            title="Лекция о канонах", category=self.lectures,
            recorded_on=datetime.date(2020, 4, 29),
            video_url="https://youtu.be/r_hQ6y5UVk8")
        self.hidden = Video.objects.create(
            title="Скрытая беседа", category=self.talks, is_published=False,
            video_url="https://youtu.be/wtahHjjXOys")

    def test_the_page_lets_youtube_see_the_embedding_site(self):
        r = self.client.get(reverse("videos:talks"))
        self.assertEqual(r["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_the_page_lists_the_talks_newest_first_with_links(self):
        r = self.client.get(reverse("videos:talks"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "https://youtu.be/gukE2gDpSG0")
        self.assertContains(r, self.newer.get_absolute_url())
        body = r.content.decode()
        self.assertLess(body.index("Беседа о Символе веры"),
                        body.index("Евангелие от Луки, глава 1"))
        self.assertNotContains(r, "Скрытая беседа")
        self.assertContains(r, "по-русски")
        self.assertContains(r, "по-английски")

    def test_the_lectures_have_their_own_block(self):
        body = self.client.get(reverse("videos:talks")).content.decode()
        self.assertIn("Лекция о канонах", body)
        self.assertLess(body.index("Евангелие от Луки, глава 1"), body.index("Лекция о канонах"))

    def test_the_player_plays_the_page_rows_and_not_a_hidden_video(self):
        r = self.client.get(reverse("videos:talks"))
        self.assertContains(r, "youtube-nocookie.com/embed/gukE2gDpSG0?playlist=7K1-P0FipEg")
        self.assertNotContains(r, "wtahHjjXOys")

    def test_the_shelf_can_point_at_a_youtube_playlist(self):
        self.talks.playlist_url = "https://www.youtube.com/playlist?list=PLtest"
        self.talks.save()
        self.assertContains(self.client.get(reverse("videos:talks")),
                            "https://www.youtube.com/playlist?list=PLtest")

    def test_the_page_is_reachable_in_english(self):
        self.addCleanup(translation.activate, "ru")
        r = self.client.get("/en" + reverse("videos:talks"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "On the Creed")

    def test_an_empty_page_still_renders(self):
        Video.objects.all().delete()
        r = self.client.get(reverse("videos:talks"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Записей бесед пока нет")

    def test_a_video_cannot_take_the_pages_address(self):
        v = Video.objects.create(title="Talks", video_url="https://youtu.be/ttttttttttt")
        self.assertNotEqual(v.slug, "talks")
        self.assertEqual(self.client.get(reverse("videos:talks")).status_code, 200)


@override_settings(MEDIA_ROOT=MEDIA)
class ManagementCommandTests(TestCase):
    def test_gallery_check_reports_the_configuration(self):
        photo(Album.objects.create(title="Праздник"))
        out = io.StringIO()
        call_command("gallery_check", stdout=out)
        self.assertIn("imagekit_enabled()      : False", out.getvalue())
        self.assertIn("local /media", out.getvalue())

    def test_the_media_move_refuses_to_run_without_imagekit(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("migrate_media_to_imagekit", stdout=io.StringIO())

    def test_the_media_move_uploads_local_files_and_rewrites_the_rows(self):
        p = photo(Album.objects.create(title="Праздник"))
        with override_settings(**IMAGEKIT_SETTINGS), \
             patch.object(ImageKitStorage, "_save", return_value="parish/gallery/photos/x.png") as save:
            call_command("migrate_media_to_imagekit", "--dry-run", stdout=io.StringIO())
            save.assert_not_called()
            call_command("migrate_media_to_imagekit", stdout=io.StringIO())
        save.assert_called_once()
        p.refresh_from_db()
        self.assertEqual(p.image.name, "parish/gallery/photos/x.png")
