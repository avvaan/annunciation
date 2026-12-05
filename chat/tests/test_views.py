# -*- coding: utf-8 -*-
"""The two endpoints behind the widget, and the limits that guard them."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import SiteSettings

from chat.ai import ChatBotError
from chat.models import ChatSettings, Conversation, Message
from chat.views import IP_HOURLY_LIMIT

from .helpers import OfflineTestCase


@override_settings(ANTHROPIC_API_KEY="test-key")
class SendViewTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("chat:send")

    def _no_daily_limit(self):
        cfg = ChatSettings.load()
        cfg.daily_message_limit = 0
        cfg.save()

    @patch("chat.ai.generate_reply", return_value="Всенощная в субботу в 17:00.")
    def test_a_guest_can_ask_and_is_answered(self, gen):
        resp = self.client.post(self.url, {"body": "Когда всенощная?"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["message"]["body"], "Когда всенощная?")
        self.assertFalse(data["message"]["from_bot"])
        self.assertEqual(data["reply"]["body"], "Всенощная в субботу в 17:00.")
        self.assertTrue(data["reply"]["from_bot"])
        self.assertRegex(data["reply"]["time"], r"^\d\d:\d\d$")
        convo = Conversation.objects.get()
        self.assertEqual(convo.messages.count(), 2)
        self.assertTrue(convo.session_key)

    def test_a_second_message_continues_the_same_conversation(self):
        seen = []

        def bot(messages, **kwargs):
            seen.append([m.body for m in messages])
            return "Ответ."

        with patch("chat.ai.generate_reply", side_effect=bot):
            self.client.post(self.url, {"body": "Первый вопрос"})
            self.client.post(self.url, {"body": "Второй вопрос"})
        self.assertEqual(Conversation.objects.count(), 1)
        self.assertEqual(Message.objects.count(), 4)
        # The whole thread went to the bot the second time.
        self.assertEqual(seen[1], ["Первый вопрос", "Ответ.", "Второй вопрос"])

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_a_signed_in_visitor_gets_their_own_thread(self, gen):
        user = get_user_model().objects.create_user("member", password="x-test-pass-1")
        self.client.force_login(user)
        self.client.post(self.url, {"body": "Вопрос"})
        self.assertEqual(Conversation.objects.get().user, user)

    @patch("chat.ai.generate_reply", side_effect=ChatBotError("down"))
    def test_a_failed_reply_falls_back_to_the_parish_contacts(self, gen):
        site = SiteSettings.get_solo()
        site.phone, site.email = "+1 555 0100", "office@example.org"
        site.save()
        reply = self.client.post(self.url, {"body": "Вопрос"}).json()["reply"]["body"]
        self.assertIn("+1 555 0100", reply)
        self.assertIn("office@example.org", reply)

    @patch("chat.ai.generate_reply", side_effect=ChatBotError("down"))
    def test_without_contacts_the_fallback_points_to_the_contact_page(self, gen):
        reply = self.client.post(self.url, {"body": "Вопрос"}).json()["reply"]["body"]
        self.assertIn(reverse("core:contact"), reply)

    @patch("chat.ai.generate_reply", side_effect=RuntimeError("boom"))
    def test_an_unexpected_crash_still_answers(self, gen):
        resp = self.client.post(self.url, {"body": "Вопрос"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["reply"]["body"])

    @patch("chat.ai.generate_reply", return_value=None)
    def test_a_declined_answer_gets_the_fallback(self, gen):
        self.assertIn("Простите", self.client.post(self.url, {"body": "?"}).json()["reply"]["body"])

    def test_an_empty_message_is_rejected(self):
        self.assertEqual(self.client.post(self.url, {"body": "   "}).status_code, 400)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_csrf_is_enforced(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        self.assertEqual(strict.post(self.url, {"body": "Вопрос"}).status_code, 403)

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_the_daily_limit_stops_the_bot(self, gen):
        cfg = ChatSettings.load()
        cfg.daily_message_limit = 2
        cfg.save()
        self.client.post(self.url, {"body": "1"})
        self.client.post(self.url, {"body": "2"})
        resp = self.client.post(self.url, {"body": "3"})
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(gen.call_count, 2)

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_a_long_question_is_truncated_not_rejected(self, gen):
        resp = self.client.post(self.url, {"body": "я" * 5000})
        self.assertEqual(len(resp.json()["message"]["body"]), 2000)

    @patch("chat.ai.generate_reply", side_effect=ChatBotError("down"))
    def test_an_english_page_is_answered_with_english_links(self, gen):
        reply = self.client.post(self.url, {"body": "Hello", "lang": "en"}).json()["reply"]["body"]
        self.assertIn("/en/contact/", reply)

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_the_page_language_reaches_the_bot(self, gen):
        self.client.post(self.url, {"body": "Hello", "lang": "en"})
        self.assertEqual(gen.call_args.kwargs["page_language"], "en")
        self.assertEqual(Conversation.objects.get().language, "en")

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_an_unknown_language_is_ignored(self, gen):
        self.client.post(self.url, {"body": "Hola", "lang": "xx"})
        self.assertEqual(gen.call_args.kwargs["page_language"], "ru")

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_office_settings_reach_the_bot(self, gen):
        cfg = ChatSettings.load()
        cfg.extra_knowledge = "Парковка за храмом."
        cfg.persona = "Кратко."
        cfg.save()
        self.client.post(self.url, {"body": "Где парковка?"})
        self.assertEqual(gen.call_args.kwargs["extra_knowledge"], "Парковка за храмом.")
        self.assertEqual(gen.call_args.kwargs["persona"], "Кратко.")

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_one_address_cannot_drain_the_ai_budget(self, gen):
        for i in range(IP_HOURLY_LIMIT):
            self.client.post(self.url, {"body": f"q{i}"}, REMOTE_ADDR="203.0.113.7")
            self.client.cookies.clear()  # a fresh "visitor" every time
        resp = self.client.post(self.url, {"body": "one more"}, REMOTE_ADDR="203.0.113.7")
        self.assertEqual(resp.status_code, 429)
        # Someone else is unaffected.
        ok = self.client.post(self.url, {"body": "hi"}, REMOTE_ADDR="203.0.113.8")
        self.assertEqual(ok.status_code, 200)

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_the_tunnel_address_is_the_visitors_not_dockers(self, gen):
        """Behind cloudflared every request comes from one private address."""
        self._no_daily_limit()
        for i in range(IP_HOURLY_LIMIT):
            self.client.post(self.url, {"body": f"q{i}"}, REMOTE_ADDR="172.18.0.5",
                             HTTP_CF_CONNECTING_IP="198.51.100.1")
        blocked = self.client.post(self.url, {"body": "x"}, REMOTE_ADDR="172.18.0.5",
                                   HTTP_CF_CONNECTING_IP="198.51.100.1")
        other = self.client.post(self.url, {"body": "x"}, REMOTE_ADDR="172.18.0.5",
                                 HTTP_CF_CONNECTING_IP="198.51.100.2")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(other.status_code, 200)

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_a_forged_header_from_outside_buys_nothing(self, gen):
        self._no_daily_limit()
        for i in range(IP_HOURLY_LIMIT):
            self.client.post(self.url, {"body": f"q{i}"}, REMOTE_ADDR="9.9.9.9",
                             HTTP_CF_CONNECTING_IP=f"198.51.100.{i % 250}",
                             HTTP_X_FORWARDED_FOR=f"192.0.2.{i % 250}")
        resp = self.client.post(self.url, {"body": "x"}, REMOTE_ADDR="9.9.9.9",
                                HTTP_CF_CONNECTING_IP="198.51.100.251")
        self.assertEqual(resp.status_code, 429)

    def test_send_is_refused_when_the_bot_is_off(self):
        cfg = ChatSettings.load()
        cfg.enabled = False
        cfg.save()
        resp = self.client.post(self.url, {"body": "Вопрос"})
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(Message.objects.count(), 0)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_send_says_unavailable_without_a_key(self):
        resp = self.client.post(self.url, {"body": "Вопрос"})
        self.assertEqual(resp.status_code, 503)
        self.assertIn("недоступен", resp.json()["error"])
        self.assertEqual(Message.objects.count(), 0)


@override_settings(ANTHROPIC_API_KEY="test-key")
class HistoryViewTests(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("chat:history")

    def test_a_fresh_visitor_gets_an_empty_thread_and_no_session(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.json(), {"enabled": True, "messages": []})
        self.assertNotIn("sessionid", resp.cookies)
        self.assertIn("no-cache", resp["Cache-Control"])

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_returns_the_thread_after_a_message(self, gen):
        self.client.post(reverse("chat:send"), {"body": "Вопрос"})
        messages = self.client.get(self.url).json()["messages"]
        self.assertEqual([m["body"] for m in messages], ["Вопрос", "Ответ."])

    @patch("chat.ai.generate_reply", return_value="Ответ.")
    def test_a_stale_thread_is_not_resumed(self, gen):
        self.client.post(reverse("chat:send"), {"body": "Вопрос"})
        Conversation.objects.update(last_message_at=timezone.now() - timedelta(days=2))
        self.assertEqual(self.client.get(self.url).json()["messages"], [])

    def test_a_long_thread_opens_on_its_latest_turns(self):
        user = get_user_model().objects.create_user("member", password="x-test-pass-1")
        self.client.force_login(user)
        convo = Conversation.objects.create(user=user)
        for i in range(120):
            Message.objects.create(conversation=convo, role="visitor", body=f"m{i}")
        messages = self.client.get(self.url).json()["messages"]
        self.assertEqual(len(messages), 100)
        self.assertEqual(messages[-1]["body"], "m119")

    def test_reports_the_bot_being_off(self):
        cfg = ChatSettings.load()
        cfg.enabled = False
        cfg.save()
        self.assertEqual(self.client.get(self.url).json()["enabled"], False)

    @override_settings(ANTHROPIC_API_KEY="")
    def test_reports_the_bot_off_without_a_key(self):
        self.assertEqual(self.client.get(self.url).json()["enabled"], False)

    def test_someone_elses_thread_is_not_shown(self):
        convo = Conversation.objects.create(session_key="someone-else")
        Message.objects.create(conversation=convo, role="visitor", body="чужое")
        self.assertEqual(self.client.get(self.url).json()["messages"], [])


class ChatSettingsModelTests(OfflineTestCase):
    def test_load_is_a_singleton(self):
        a = ChatSettings.load()
        b = ChatSettings.load()
        self.assertEqual(a.pk, 1)
        self.assertEqual(a.pk, b.pk)
        ChatSettings(enabled=False).save()
        self.assertEqual(ChatSettings.objects.count(), 1)
        self.assertFalse(ChatSettings.load().enabled)

    def test_the_default_album_title(self):
        self.assertEqual(ChatSettings.load().album_title, "От наших прихожан")
