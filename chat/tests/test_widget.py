# -*- coding: utf-8 -*-
"""The floating widget, the context processor that decides whether it shows,
the rate-limit helper, the admin pages and the ask_bot command."""
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import translation

from chat import ratelimit
from chat.context_processors import chat_bot
from chat.models import ChatSettings, Conversation, Message, PhotoSubmission

from .helpers import Block, OfflineTestCase, Response, create_mock, text_response


def _render(**context):
    request = RequestFactory().get("/")
    from django.contrib.auth.models import AnonymousUser

    request.user = AnonymousUser()
    return render_to_string("chat/_widget.html", context, request=request)


class WidgetRenderTests(OfflineTestCase):
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_widget_renders_when_the_bot_is_on(self):
        html = _render()
        self.assertIn('id="pchat"', html)
        self.assertIn(reverse("chat:send"), html)
        self.assertIn(reverse("chat:history"), html)
        self.assertIn("/static/css/chat.css", html)
        self.assertIn("/static/js/chat.js", html)
        self.assertIn('data-csrf="', html)
        self.assertIn("Задать вопрос", html)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_no_key_no_widget(self):
        self.assertNotIn("pchat", _render())

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_switched_off_in_the_admin_no_widget(self):
        cfg = ChatSettings.load()
        cfg.enabled = False
        cfg.save()
        self.assertNotIn("pchat", _render())

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_page_language_is_handed_to_the_script(self):
        with translation.override("en"):
            self.assertIn('data-lang="en"', _render())
        with translation.override("ru"):
            self.assertIn('data-lang="ru"', _render())

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_photo_button_only_with_a_gallery(self):
        self.assertIn('id="pchat-file"', _render())
        with patch("chat.photos.gallery_available", return_value=False):
            self.assertNotIn('id="pchat-file"', _render())

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_the_photo_button_can_be_switched_off(self):
        cfg = ChatSettings.load()
        cfg.photo_uploads_enabled = False
        cfg.save()
        self.assertNotIn('id="pchat-file"', _render())

    def test_the_include_works_from_a_plain_context(self):
        html = _render(chat_bot_enabled=True, chat_photos_enabled=True)
        self.assertIn('id="pchat-attach"', html)

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_public_pages_still_render(self):
        self.assertEqual(self.client.get(reverse("core:home")).status_code, 200)


class ContextProcessorTests(OfflineTestCase):
    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_on_with_a_key(self):
        ctx = chat_bot(RequestFactory().get("/"))
        self.assertTrue(ctx["chat_bot_enabled"])
        self.assertTrue(ctx["chat_photos_enabled"])
        with patch("chat.photos.gallery_available", return_value=False):
            self.assertFalse(chat_bot(RequestFactory().get("/"))["chat_photos_enabled"])

    @override_settings(ANTHROPIC_API_KEY="")
    def test_off_without_a_key(self):
        self.assertFalse(chat_bot(RequestFactory().get("/"))["chat_bot_enabled"])

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_a_missing_table_does_not_break_the_page(self):
        with patch("chat.models.ChatSettings.load", side_effect=RuntimeError("no table")):
            self.assertFalse(chat_bot(RequestFactory().get("/"))["chat_bot_enabled"])

    def test_lazy_no_query_until_used(self):
        with self.assertNumQueries(0):
            chat_bot(RequestFactory().get("/"))


class RateLimitTests(OfflineTestCase):
    def _req(self, remote, cf=None, xff=None):
        meta = {"REMOTE_ADDR": remote}
        if cf is not None:
            meta["HTTP_CF_CONNECTING_IP"] = cf
        if xff is not None:
            meta["HTTP_X_FORWARDED_FOR"] = xff
        return RequestFactory().get("/", **meta)

    def test_the_tunnel_header_is_trusted_from_a_private_peer(self):
        self.assertEqual(ratelimit.client_ip(self._req("172.18.0.4", cf="9.9.9.9")), "9.9.9.9")
        self.assertEqual(ratelimit.client_ip(self._req("127.0.0.1", cf="9.9.9.9")), "9.9.9.9")

    def test_the_header_is_ignored_from_a_public_peer(self):
        self.assertEqual(ratelimit.client_ip(self._req("8.8.8.8", cf="9.9.9.9")), "8.8.8.8")

    def test_x_forwarded_for_is_never_trusted(self):
        self.assertEqual(ratelimit.client_ip(self._req("172.18.0.4", xff="9.9.9.9")), "172.18.0.4")

    def test_a_garbled_header_falls_back_to_the_peer(self):
        self.assertEqual(ratelimit.client_ip(self._req("172.18.0.4", cf="not-an-ip")), "172.18.0.4")

    def test_ipv6_is_counted_by_its_64(self):
        a = ratelimit.client_key(self._req("::1", cf="2001:db8:1:2:aaaa::1"))
        b = ratelimit.client_key(self._req("::1", cf="2001:db8:1:2:bbbb::2"))
        self.assertEqual(a, b)
        self.assertEqual(a, "2001:db8:1:2::/64")

    def test_an_unreadable_address_shares_one_bucket(self):
        self.assertEqual(ratelimit.client_key(self._req("")), ratelimit.UNKNOWN)
        self.assertEqual(ratelimit.client_key(self._req("garbage")), ratelimit.UNKNOWN)

    def test_hit_counts_up_to_the_limit(self):
        req = self._req("8.8.8.8")
        self.assertFalse(any(ratelimit.hit("t", req, 3) for _ in range(3)))
        self.assertTrue(ratelimit.hit("t", req, 3))
        self.assertFalse(ratelimit.hit("other-bucket", req, 3))

    def test_a_zero_limit_means_no_limit(self):
        req = self._req("8.8.8.8")
        self.assertFalse(any(ratelimit.hit("t0", req, 0) for _ in range(50)))

    def test_the_address_itself_is_not_in_the_cache_key(self):
        from django.core.cache import cache

        ratelimit.hit("t", self._req("8.8.8.8"), 3)
        keys = list(getattr(cache, "_cache", {}).keys())
        self.assertTrue(keys)
        self.assertFalse(any("8.8.8.8" in k for k in keys))


# The admin pages pull in Django's own CSS, which the manifest storage only
# knows after collectstatic.
PLAIN_STATIC = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=PLAIN_STATIC)
class AdminTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        ChatSettings.load()
        self.admin = get_user_model().objects.create_superuser("office", "office@example.org",
                                                               "x-test-pass-1")
        self.client.force_login(self.admin)

    def test_the_settings_page_opens_on_the_one_row(self):
        resp = self.client.get(reverse("admin:chat_chatsettings_changelist"))
        self.assertRedirects(resp, reverse("admin:chat_chatsettings_change", args=[1]))
        page = self.client.get(reverse("admin:chat_chatsettings_change", args=[1]))
        self.assertContains(page, "Чат включён")

    @override_settings(ANTHROPIC_API_KEY="")
    def test_the_settings_page_warns_without_a_key(self):
        page = self.client.get(reverse("admin:chat_chatsettings_change", args=[1]))
        self.assertContains(page, "ANTHROPIC_API_KEY")

    def test_conversations_are_readable_not_editable(self):
        convo = Conversation.objects.create(session_key="abc", language="ru")
        Message.objects.create(conversation=convo, role="visitor", body="Когда литургия?")
        listing = self.client.get(reverse("admin:chat_conversation_changelist"))
        self.assertContains(listing, "Когда литургия?")
        page = self.client.get(reverse("admin:chat_conversation_change", args=[convo.pk]))
        self.assertContains(page, "Когда литургия?")
        self.assertNotContains(page, 'name="_save"')

    def test_a_photo_submission_links_to_the_gallery_photo(self):
        from gallery.models import Album, Photo

        album = Album.objects.create(title="От наших прихожан")
        photo = Photo.objects.create(album=album, image="gallery/photos/a.png", is_approved=False)
        convo = Conversation.objects.create(session_key="abc")
        PhotoSubmission.objects.create(conversation=convo, verdict="refer", photo_id=photo.pk,
                                       reason="На снимке ребёнок один.")
        resp = self.client.get(reverse("admin:chat_photosubmission_changelist"))
        self.assertContains(resp, "/media/gallery/photos/a.png")
        self.assertContains(resp, reverse("admin:gallery_photo_change", args=[photo.pk]))
        self.assertContains(resp, "ждёт решения")

    def test_photo_submissions_list_without_a_gallery(self):
        convo = Conversation.objects.create(session_key="abc")
        PhotoSubmission.objects.create(conversation=convo, verdict="rejected", reason="Реклама.")
        resp = self.client.get(reverse("admin:chat_photosubmission_changelist"))
        self.assertContains(resp, "Реклама.")


@override_settings(ANTHROPIC_API_KEY="test-key", CHAT_BOT_MODEL="claude-sonnet-5-5")
class AskBotCommandTests(OfflineTestCase):
    @patch("anthropic.Anthropic")
    def test_prints_the_answer_and_saves_nothing(self, anthropic_cls):
        create_mock(anthropic_cls).return_value = text_response("Литургия в 9:30.")
        out = StringIO()
        call_command("ask_bot", "Когда литургия?", stdout=out)
        self.assertIn("Литургия в 9:30.", out.getvalue())
        self.assertEqual(Conversation.objects.count(), 0)

    @patch("anthropic.Anthropic")
    def test_show_prompt(self, anthropic_cls):
        create_mock(anthropic_cls).return_value = text_response("Да.")
        out = StringIO()
        call_command("ask_bot", "Hello", "--lang", "en", "--show-prompt", stdout=out)
        self.assertIn("OLD (JULIAN) CALENDAR", out.getvalue())

    @patch("anthropic.Anthropic")
    def test_no_text_is_an_error(self, anthropic_cls):
        create_mock(anthropic_cls).return_value = Response([Block(type="thinking")],
                                                           stop_reason="refusal")
        with self.assertRaises(CommandError):
            call_command("ask_bot", "?", stdout=StringIO())

    @override_settings(ANTHROPIC_API_KEY="")
    def test_no_key_is_an_error(self):
        with self.assertRaises(CommandError):
            call_command("ask_bot", "?", stdout=StringIO())
