"""The newsletter campaign API (newsletter/api.py), ported from St Nina's
tests. No real mail (locmem backend) and no real downloads (requests.get is
mocked)."""
import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from django.urls import reverse

from .email_utils import render_campaign_html
from .models import CampaignSend, EmailCampaign, Subscriber

TOKEN = "newsletter-test-token"
TOKEN_SHA = hashlib.sha256(TOKEN.encode()).hexdigest()
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
CARD = "background:#15375f"  # the branded card's header band

LIST_URL = "/newsletter/api/campaigns/"


def flat(html):
    """Stored HTML without the one-block-per-line layout format_html adds."""
    return re.sub(r"\n\s*", "", html)


def detail_url(pk):
    return f"/newsletter/api/campaigns/{pk}/"


class _Base(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        patcher = override_settings(
            NEWSLETTER_API_TOKEN_SHA256=TOKEN_SHA,
            SITE_URL="https://example.org",
            MEDIA_ROOT=self.media,
            STORAGES={
                "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
                "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
            },
        )
        patcher.enable()
        self.addCleanup(patcher.disable)
        Subscriber.objects.create(name="A", email="a@example.org", is_active=True)
        Subscriber.objects.create(name="B", email="b@example.org", is_active=True)
        Subscriber.objects.create(name="C", email="c@example.org", is_active=False)

    def post_json(self, url, data, **extra):
        return self.client.post(url, json.dumps(data), content_type="application/json",
                                **{**AUTH, **extra})

    def patch_json(self, url, data):
        return self.client.patch(url, json.dumps(data), content_type="application/json", **AUTH)

    def draft(self, **fields):
        defaults = dict(title="Draft", subject="Subject", html_content="<p>Hello</p>", publish_to_blog=False)
        defaults.update(fields)
        return EmailCampaign.objects.create(**defaults)

    def stored_files(self):
        return [p for p in Path(self.media).rglob("*") if p.is_file()]


class AuthTests(_Base):
    def test_missing_token_is_401(self):
        self.assertEqual(self.client.get(LIST_URL).status_code, 401)

    def test_wrong_token_is_401(self):
        response = self.client.get(LIST_URL, HTTP_AUTHORIZATION="Bearer nope")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"ok": False, "error": "unauthorized"})

    def test_blank_setting_switches_the_api_off(self):
        campaign = self.draft()
        with override_settings(NEWSLETTER_API_TOKEN_SHA256=""):
            self.assertEqual(self.client.get(LIST_URL, **AUTH).status_code, 401)
            self.assertEqual(self.post_json(f"{detail_url(campaign.pk)}send/",
                                            {"confirm": True}).status_code, 401)
        self.assertEqual(len(mail.outbox), 0)

    def test_the_blog_token_does_not_open_it(self):
        with override_settings(NEWSLETTER_API_TOKEN_SHA256="0" * 64, BLOG_PUBLISH_TOKEN_SHA256=TOKEN_SHA):
            self.assertEqual(self.client.get(LIST_URL, **AUTH).status_code, 401)

    def test_method_checked_first(self):
        response = self.client.delete(LIST_URL, **AUTH)
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "GET, POST")

    def test_unknown_campaign_is_404(self):
        self.assertEqual(self.client.get(detail_url(999), **AUTH).status_code, 404)

    def test_no_english_twin(self):
        self.assertEqual(self.client.get("/en" + LIST_URL, **AUTH).status_code, 404)


class ListAndDetailTests(_Base):
    def test_list_shows_recent_campaigns_and_recipient_count(self):
        self.draft(title="One")
        self.draft(title="Two", status=EmailCampaign.STATUS_SENT, total_sent=5)
        response = self.client.get(LIST_URL + "?limit=1", **AUTH)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["recipient_count"], 2)  # the unconfirmed one is not counted
        self.assertEqual(len(body["campaigns"]), 1)
        row = body["campaigns"][0]
        for key in ("id", "title", "subject", "preheader", "status", "publish_to_blog", "created_at",
                    "sent_at", "total_sent", "total_failed", "admin_url"):
            self.assertIn(key, row)
        self.assertNotIn("html_content", row)

    def test_recipient_count_is_the_sends_own_query(self):
        with mock.patch("newsletter.email_utils.campaign_recipients",
                        return_value=Subscriber.objects.filter(email="a@example.org")):
            self.assertEqual(self.client.get(LIST_URL, **AUTH).json()["recipient_count"], 1)

    def test_bad_limit_is_400(self):
        self.assertEqual(self.client.get(LIST_URL + "?limit=0", **AUTH).status_code, 400)
        self.assertEqual(self.client.get(LIST_URL + "?limit=x", **AUTH).status_code, 400)

    def test_detail_has_html_and_progress(self):
        campaign = self.draft(status=EmailCampaign.STATUS_SENDING)
        CampaignSend.objects.create(campaign=campaign, email="a@example.org", success=True)
        body = self.client.get(detail_url(campaign.pk), **AUTH).json()["campaign"]
        self.assertEqual(body["html_content"], "<p>Hello</p>")
        self.assertEqual(body["progress"], {"recipients": 2, "processed": 1,
                                            "delivered": 1, "failed": 0})


class CreateTests(_Base):
    TEXT = ("Дорогие братья и сёстры!\n\nСегодня в 18:00 <в Zoom>:\nhttps://zoom.us/j/123\n\n"
            "Настоятель\nи приходской совет")

    def test_text_becomes_paragraphs_with_clickable_links(self):
        response = self.post_json(LIST_URL, {
            "title": "Беседа", "subject": "Сегодня", "preheader": "В 18:00", "text": self.TEXT})
        self.assertEqual(response.status_code, 201, response.content)
        campaign = EmailCampaign.objects.get()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)
        self.assertEqual((campaign.title, campaign.subject, campaign.preheader),
                         ("Беседа", "Сегодня", "В 18:00"))
        self.assertTrue(campaign.publish_to_blog)  # the default
        html = flat(campaign.html_content)
        self.assertIn("<p>Дорогие братья и сёстры!</p>", html)
        self.assertIn("<p>Сегодня в 18:00 &lt;в Zoom&gt;:<br>"
                      '<a href="https://zoom.us/j/123">https://zoom.us/j/123</a></p>', html)
        self.assertIn("<p>Настоятель<br>и приходской совет</p>", html)
        # Rendered like an admin-typed fragment: inside the branded card.
        self.assertIn(CARD, render_campaign_html(html))
        self.assertEqual(response.json()["campaign"]["id"], campaign.pk)
        self.assertEqual(len(mail.outbox), 0)

    def test_html_is_kept_title_defaults_to_subject_and_blog_can_be_off(self):
        self.post_json(LIST_URL, {"subject": "S", "html": "<p>Hi <b>there</b></p>", "publish_to_blog": False})
        campaign = EmailCampaign.objects.get()
        self.assertEqual(campaign.title, "S")
        self.assertFalse(campaign.publish_to_blog)
        self.assertIn("<p>Hi <b>there</b></p>", flat(campaign.html_content))

    def test_image_upload_goes_to_the_bottom_by_default(self):
        response = self.client.post(LIST_URL, {
            "subject": "S", "text": "Body text", "image_alt": 'Афиша "1054"',
            "image": SimpleUploadedFile("poster-1054.jpg", JPEG, content_type="image/jpeg"),
        }, **AUTH)
        self.assertEqual(response.status_code, 201, response.content)
        html = EmailCampaign.objects.get().html_content
        image_url = response.json()["image_url"]
        self.assertTrue(image_url.startswith("https://example.org/media/newsletter/images/poster-1054"))
        self.assertIn(f'src="{image_url}"', html)
        self.assertIn('alt="Афиша &quot;1054&quot;"', html)
        self.assertLess(html.index("Body text"), html.index("<img"))
        self.assertEqual(len(self.stored_files()), 1)
        # Not mistaken for a 600px house layout: still gets the branded card.
        self.assertIn(CARD, render_campaign_html(html))

    def test_image_on_top(self):
        self.client.post(LIST_URL, {
            "subject": "S", "text": "Body text", "image_position": "top",
            "image": SimpleUploadedFile("p.png", b"\x89PNG\r\n\x1a\n" + b"0" * 20),
        }, **AUTH)
        html = EmailCampaign.objects.get().html_content
        self.assertLess(html.index("<img"), html.index("Body text"))

    def test_image_in_a_full_document_goes_inside_body(self):
        self.client.post(LIST_URL, {
            "subject": "S", "html": "<html><body><p>X</p></body></html>",
            "image": SimpleUploadedFile("p.jpg", JPEG),
        }, **AUTH)
        html = flat(EmailCampaign.objects.get().html_content)
        self.assertLess(html.index("<p>X</p>"), html.index("<img"))
        self.assertLess(html.index("<img"), html.index("</body>"))

    def test_image_url_is_downloaded_and_stored(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.headers = {"Content-Type": "image/jpeg"}
        fake.iter_content.return_value = [JPEG]
        with mock.patch("newsletter.api.requests.get", return_value=fake) as get:
            response = self.post_json(LIST_URL, {
                "subject": "S", "text": "T", "image_url": "https://img.example.com/a/poster.jpg"})
        self.assertEqual(response.status_code, 201, response.content)
        get.assert_called_once()
        self.assertIn("/media/newsletter/images/poster", response.json()["image_url"])
        self.assertEqual(len(self.stored_files()), 1)

    def test_a_download_that_is_not_an_image_is_refused(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        fake.headers = {"Content-Type": "text/html"}
        fake.iter_content.return_value = [b"<html>"]
        with mock.patch("newsletter.api.requests.get", return_value=fake):
            response = self.post_json(LIST_URL, {
                "subject": "S", "text": "T", "image_url": "https://img.example.com/page"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(EmailCampaign.objects.exists())

    def test_image_url_already_on_the_site_is_used_as_is(self):
        with mock.patch("newsletter.api.requests.get") as get:
            response = self.post_json(LIST_URL, {
                "subject": "S", "text": "T", "image_url": "https://example.org/media/gallery/a.jpg"})
        get.assert_not_called()
        self.assertEqual(response.status_code, 201)
        self.assertIn('src="https://example.org/media/gallery/a.jpg"', EmailCampaign.objects.get().html_content)

    def test_dry_run_writes_nothing(self):
        response = self.client.post(LIST_URL, {
            "subject": "S", "text": "Hello https://zoom.us/j/1", "dry_run": "true",
            "image": SimpleUploadedFile("p.jpg", JPEG),
        }, **AUTH)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body["dry_run"])
        self.assertFalse(body["created"])
        self.assertIn('<a href="https://zoom.us/j/1"', body["campaign"]["html_content"])
        self.assertIn("<img", body["campaign"]["html_content"])
        self.assertIsNone(body["campaign"]["id"])
        self.assertEqual(EmailCampaign.objects.count(), 0)
        self.assertEqual(self.stored_files(), [])

    def test_refusals(self):
        cases = [
            {"text": "no subject"},
            {"subject": "S"},
            {"subject": "S", "text": "a", "html": "<p>b</p>"},
            {"subject": "S", "text": "a", "colour": "red"},
            {"subject": "S", "text": "a", "image_position": "middle"},
            {"subject": "S", "text": "a", "image_url": "ftp://x/y.jpg"},
            {"subject": "S", "text": "a", "publish_to_blog": "maybe"},
            {"subject": "x" * 201, "text": "a"},
        ]
        for data in cases:
            with self.subTest(data=data):
                self.assertEqual(self.post_json(LIST_URL, data).status_code, 400)
        fake_jpg = SimpleUploadedFile("p.jpg", b"GIF89a not a jpeg")
        response = self.client.post(LIST_URL, {"subject": "S", "text": "a", "image": fake_jpg}, **AUTH)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.post_json(LIST_URL, ["not", "an", "object"]).status_code, 400)
        self.assertEqual(EmailCampaign.objects.count(), 0)

    @override_settings(NEWSLETTER_API_MAX_IMAGE_BYTES=10)
    def test_too_large_upload_is_413(self):
        response = self.client.post(LIST_URL, {
            "subject": "S", "text": "a", "image": SimpleUploadedFile("p.jpg", JPEG)}, **AUTH)
        self.assertEqual(response.status_code, 413)


class PatchTests(_Base):
    def test_patch_edits_a_draft(self):
        campaign = self.draft()
        response = self.patch_json(detail_url(campaign.pk),
                                   {"subject": "New subject", "text": "New body"})
        self.assertEqual(response.status_code, 200, response.content)
        campaign.refresh_from_db()
        self.assertEqual(campaign.subject, "New subject")
        self.assertEqual(campaign.title, "Draft")
        self.assertIn("<p>New body</p>", flat(campaign.html_content))
        self.assertNotIn("Hello", campaign.html_content)

    def test_patch_image_alone_is_added_to_the_body(self):
        campaign = self.draft()
        response = self.client.patch(
            detail_url(campaign.pk),
            data=encode_multipart(BOUNDARY, {
                "image": SimpleUploadedFile("p.jpg", JPEG), "image_position": "top"}),
            content_type=MULTIPART_CONTENT, **AUTH)
        self.assertEqual(response.status_code, 200, response.content)
        campaign.refresh_from_db()
        self.assertLess(campaign.html_content.index("<img"), campaign.html_content.index("Hello"))

    def test_patch_dry_run_changes_nothing(self):
        campaign = self.draft()
        response = self.patch_json(detail_url(campaign.pk), {"subject": "X", "dry_run": True})
        self.assertEqual(response.json()["campaign"]["subject"], "X")
        campaign.refresh_from_db()
        self.assertEqual(campaign.subject, "Subject")

    def test_only_drafts_can_be_patched(self):
        for status in (EmailCampaign.STATUS_SENDING, EmailCampaign.STATUS_SENT):
            campaign = self.draft(status=status)
            response = self.patch_json(detail_url(campaign.pk), {"subject": "X"})
            self.assertEqual(response.status_code, 409)
            campaign.refresh_from_db()
            self.assertEqual(campaign.subject, "Subject")


class TestSendTests(_Base):
    def test_goes_to_exactly_one_address_and_records_nothing(self):
        campaign = self.draft(preheader="Pre")
        response = self.post_json(f"{detail_url(campaign.pk)}test/", {"to": "priest@example.org"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["subject"], "[ТЕСТ] Subject")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["priest@example.org"])
        self.assertEqual(message.cc, [])
        self.assertEqual(message.bcc, [])
        self.assertEqual(message.subject, "[ТЕСТ] Subject")
        self.assertIn("Hello", message.body)
        self.assertIn('data-preheader="true"', message.body)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)
        self.assertEqual((campaign.total_sent, campaign.total_failed), (0, 0))
        self.assertIsNone(campaign.sent_at)
        self.assertEqual(CampaignSend.objects.count(), 0)

    def test_needs_one_valid_address(self):
        campaign = self.draft()
        for to in (None, "", "not-an-address", "a@example.org, b@example.org", ["a@example.org"]):
            with self.subTest(to=to):
                response = self.post_json(f"{detail_url(campaign.pk)}test/", {"to": to})
                self.assertEqual(response.status_code, 400)
        self.assertEqual(len(mail.outbox), 0)


class SendTests(_Base):
    def send_url(self, campaign):
        return f"{detail_url(campaign.pk)}send/"

    def test_send_requires_confirm(self):
        campaign = self.draft()
        for data in ({}, {"confirm": False}):
            response = self.post_json(self.send_url(campaign), data)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["recipient_count"], 2)
        self.assertEqual(len(mail.outbox), 0)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)

    def test_send_goes_to_every_active_subscriber_once(self):
        campaign = self.draft()
        response = self.post_json(self.send_url(campaign), {"confirm": True})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["sent"], response.json()["failed"]), (2, 0))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["a@example.org", "b@example.org"])
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_SENT)
        self.assertEqual(campaign.total_sent, 2)

        again = self.post_json(self.send_url(campaign), {"confirm": True})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_campaign_being_sent_is_refused(self):
        campaign = self.draft(status=EmailCampaign.STATUS_SENDING)
        self.assertEqual(self.post_json(self.send_url(campaign), {"confirm": True}).status_code, 409)
        self.assertEqual(len(mail.outbox), 0)

    def test_a_claim_lost_to_a_parallel_send_is_409(self):
        campaign = self.draft()
        with mock.patch("newsletter.email_utils.send_campaign") as send:
            # Another request claims the draft between the check and the send.
            real_filter = EmailCampaign.objects.filter

            def claimed_elsewhere(*args, **kwargs):
                if kwargs.get("status") == EmailCampaign.STATUS_DRAFT:
                    real_filter(pk=campaign.pk).update(status=EmailCampaign.STATUS_SENDING)
                return real_filter(*args, **kwargs)

            with mock.patch.object(EmailCampaign.objects, "filter", side_effect=claimed_elsewhere):
                response = self.post_json(self.send_url(campaign), {"confirm": True})
        self.assertEqual(response.status_code, 409)
        send.assert_not_called()

    def test_empty_campaign_is_refused(self):
        campaign = self.draft(html_content="  ")
        self.assertEqual(self.post_json(self.send_url(campaign), {"confirm": True}).status_code, 400)

    def test_send_uses_the_admins_function(self):
        api_campaign = self.draft(title="api")
        admin_campaign = self.draft(title="admin")
        with mock.patch("newsletter.email_utils.send_campaign", return_value=(2, 0)) as send:
            response = self.post_json(self.send_url(api_campaign), {"confirm": True})
            self.assertEqual(response.status_code, 200, response.content)
            self.client.force_login(get_user_model().objects.create_superuser(
                "boss", "boss@example.org", "pw"))
            self.client.post(reverse("admin:newsletter_emailcampaign_send",
                                     args=[admin_campaign.pk]))
        self.assertEqual([c.args[0].pk for c in send.call_args_list],
                         [api_campaign.pk, admin_campaign.pk])
        self.assertEqual(len(mail.outbox), 0)

    def test_a_failed_send_goes_back_to_draft_as_in_the_admin(self):
        campaign = self.draft()
        with mock.patch("newsletter.email_utils.send_campaign", side_effect=RuntimeError("smtp down")):
            response = self.post_json(self.send_url(campaign), {"confirm": True})
        self.assertEqual(response.status_code, 500)
        self.assertIn("smtp down", response.json()["error"])
        self.assertEqual(response.json()["campaign"]["status"], EmailCampaign.STATUS_DRAFT)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)
