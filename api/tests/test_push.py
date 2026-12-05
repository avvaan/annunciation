# -*- coding: utf-8 -*-
"""Push notices: each phone in its language, dead phones switched off, the
eve-of-feast command sent once, and the admin's "send" that never sends
twice. Expo is never reached: ``api.push._post`` is always a mock."""
from datetime import date
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from chat.tests.test_widget import PLAIN_STATIC

from api import push
from api.models import Device, PushMessage


def ok(n):
    return [{"status": "ok"}] * n


class PushTests(TestCase):
    def setUp(self):
        self.ru = Device.objects.create(token="ExponentPushToken[ru-device-000001]", lang="ru")
        self.en = Device.objects.create(token="ExponentPushToken[en-device-000001]", lang="en")
        self.quiet = Device.objects.create(token="ExponentPushToken[no-feasts-00001]",
                                           feasts=False)

    def test_each_phone_gets_its_language_and_dead_phones_are_switched_off(self):
        message = PushMessage.objects.create(topic="announcements", title_ru="Вечерня перенесена",
                                             body_ru="В 17:00", title_en="Vespers moved",
                                             body_en="At 5 PM")
        tickets = [{"status": "ok"}, {"status": "ok"},
                   {"status": "error", "details": {"error": "DeviceNotRegistered"}}]
        with patch.object(push, "_post", return_value=tickets) as post:
            sent, failed = push.send(message)

        payload = post.call_args.args[0]
        titles = {m["to"]: m["title"] for m in payload}
        self.assertEqual(titles[self.ru.token], "Вечерня перенесена")
        self.assertEqual(titles[self.en.token], "Vespers moved")
        self.assertEqual((sent, failed), (2, 1))
        message.refresh_from_db()
        self.assertIsNotNone(message.sent_at)
        self.assertEqual((message.sent_count, message.failed_count), (2, 1))
        dead = Device.objects.get(token=payload[2]["to"])
        self.assertFalse(dead.is_active)
        self.assertEqual(dead.last_error, "DeviceNotRegistered")

    def test_english_phones_read_russian_when_there_is_no_translation(self):
        message = PushMessage.objects.create(title_ru="Только по-русски")
        with patch.object(push, "_post", return_value=ok(3)) as post:
            push.send(message)
        self.assertEqual({m["title"] for m in post.call_args.args[0]}, {"Только по-русски"})

    def test_the_topic_is_respected(self):
        message = PushMessage.objects.create(topic="feasts", title_ru="Завтра: Пасха")
        with patch.object(push, "_post", return_value=ok(2)) as post:
            push.send(message)
        self.assertNotIn(self.quiet.token, [m["to"] for m in post.call_args.args[0]])

    def test_switched_off_phones_are_skipped(self):
        Device.objects.update(is_active=False)
        with patch.object(push, "_post") as post:
            self.assertEqual(push.send(PushMessage.objects.create(title_ru="x")), (0, 0))
        post.assert_not_called()

    def test_a_refused_batch_counts_as_failed(self):
        with patch.object(push, "_post", side_effect=OSError("expo down")):
            self.assertEqual(push.send(PushMessage.objects.create(title_ru="x")), (0, 3))

    def test_an_announcement_opens_in_the_app(self):
        from core.models import Announcement

        notice = Announcement.objects.create(title="Трапеза", content="После литургии.")
        message = PushMessage.objects.create(title_ru="Трапеза", announcement=notice)
        with patch.object(push, "_post", return_value=ok(3)) as post:
            push.send(message)
        self.assertEqual(post.call_args.args[0][0]["data"],
                         {"topic": "announcements", "announcement": notice.pk})

    def test_batches_of_a_hundred(self):
        Device.objects.bulk_create(
            Device(token=f"ExponentPushToken[bulk-device-{i:06d}]") for i in range(150))
        with patch.object(push, "_post", side_effect=lambda batch: ok(len(batch))) as post:
            sent, failed = push.send(PushMessage.objects.create(title_ru="x"))
        self.assertEqual([len(c.args[0]) for c in post.call_args_list], [100, 53])
        self.assertEqual((sent, failed), (153, 0))


class ExpoRequestTests(TestCase):
    """The one function that talks to Expo, with requests itself mocked."""

    @override_settings(EXPO_ACCESS_TOKEN="expo-test-token")
    def test_the_access_token_is_sent_when_set(self):
        with patch("api.push.requests.post") as post:
            post.return_value.json.return_value = {"data": ok(1)}
            self.assertEqual(push._post([{"to": "x"}]), ok(1))
        self.assertEqual(post.call_args.args[0], push.EXPO_PUSH_URL)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer expo-test-token")
        self.assertEqual(post.call_args.kwargs["timeout"], push.TIMEOUT)

    @override_settings(EXPO_ACCESS_TOKEN="")
    def test_no_token_no_header(self):
        with patch("api.push.requests.post") as post:
            post.return_value.json.return_value = {"data": []}
            push._post([])
        self.assertNotIn("Authorization", post.call_args.kwargs["headers"])


class FeastReminderTests(TestCase):
    def setUp(self):
        Device.objects.create(token="ExponentPushToken[ru-device-000001]", lang="ru")
        Device.objects.create(token="ExponentPushToken[en-device-000001]", lang="en")

    def _run(self, today, *args):
        out = StringIO()
        with patch("django.utils.timezone.localdate", return_value=today):
            call_command("send_feast_reminders", *args, stdout=out)
        return out.getvalue()

    def test_the_eve_of_a_feast_is_sent_once(self):
        # Tomorrow is the Nativity of Christ (7 January).
        with patch.object(push, "_post", return_value=ok(2)) as post:
            self._run(date(2027, 1, 6))
            second = self._run(date(2027, 1, 6))
        self.assertEqual(post.call_count, 1)
        self.assertIn("уже отправлено", second)
        message = PushMessage.objects.get()
        self.assertEqual(message.title_ru, "Завтра: Рождество Христово")
        self.assertEqual(message.title_en, "Tomorrow: The Nativity of Christ (Christmas)")
        self.assertEqual(message.dedupe_key, "feast:2027-01-07")
        self.assertEqual(message.topic, "feasts")
        titles = {m["title"] for m in post.call_args.args[0]}
        self.assertEqual(titles, {message.title_ru, message.title_en})

    def test_the_patronal_feast(self):
        with patch.object(push, "_post", return_value=ok(2)):
            self._run(date(2027, 4, 6))
        self.assertIn("Благовещение", PushMessage.objects.get().title_ru)

    def test_an_ordinary_day_sends_nothing(self):
        with patch.object(push, "_post") as post:
            self.assertIn("нет", self._run(date(2026, 10, 10)))
        post.assert_not_called()
        self.assertFalse(PushMessage.objects.exists())

    def test_dry_run_sends_nothing(self):
        with patch.object(push, "_post") as post:
            out = self._run(date(2027, 1, 6), "--dry-run")
        post.assert_not_called()
        self.assertIn("Рождество Христово", out)
        self.assertFalse(PushMessage.objects.exists())


@override_settings(STORAGES=PLAIN_STATIC)
class AdminTests(TestCase):
    def setUp(self):
        Device.objects.create(token="ExponentPushToken[ru-device-000001]")
        self.admin = get_user_model().objects.create_superuser("office", "office@example.org",
                                                               "x-test-pass-1")
        self.client.force_login(self.admin)

    def test_send_now_sends_once(self):
        message = PushMessage.objects.create(title_ru="Спевка перенесена")
        url = reverse("admin:api_pushmessage_changelist")
        action = {"action": "send_now", "_selected_action": [message.pk]}
        with patch.object(push, "_post", return_value=ok(1)) as post:
            first = self.client.post(url, action, follow=True)
            second = self.client.post(url, action, follow=True)
        self.assertEqual(post.call_count, 1)
        self.assertContains(first, "доставлено на 1")
        self.assertContains(second, "повторно не отправляется")

    def test_a_sent_notice_cannot_be_edited(self):
        message = PushMessage.objects.create(title_ru="Ушло", sent_at="2026-01-01T10:00Z")
        page = self.client.get(reverse("admin:api_pushmessage_change", args=[message.pk]))
        self.assertNotContains(page, 'name="title_ru"')

    def test_phones_are_listed_but_not_added_or_edited(self):
        listing = self.client.get(reverse("admin:api_device_changelist"))
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:api_device_add")).status_code, 403)

    def test_the_notice_form_opens(self):
        page = self.client.get(reverse("admin:api_pushmessage_add"))
        self.assertContains(page, 'name="title_ru"')
        self.assertContains(page, "Отправить на телефоны")
