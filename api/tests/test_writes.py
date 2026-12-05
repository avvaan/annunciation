# -*- coding: utf-8 -*-
"""The writes: names for the Liturgy through the site's own form, treba
requests (once the site takes them), and phones registering for notices —
with the key, the per-address limit and the JSON checks they share."""
from datetime import time, timedelta
from unittest.mock import patch

from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from commemorations.models import Commemoration, ServiceRequest
from core.models import SiteSettings
from services.models import ServiceDay, ServiceItem, ServiceType

from api import views
from api.models import Device

from .helpers import TOKEN, ApiTestCase

NAMES = {"requester_name": "Мария", "email": "maria@example.org",
         "living_names": ["Анны", "Иоанна"], "departed_names": "Николая"}


class CommemorationTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        site = SiteSettings.get_solo()
        site.email = "office@example.org"
        site.save()

    def test_names_are_saved_and_the_office_told(self):
        resp = self.post("commemorations", NAMES)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp["Cache-Control"], "no-store")
        note = Commemoration.objects.get(pk=resp.json()["id"])
        self.assertEqual(note.living_list, ["Анны", "Иоанна"])
        self.assertEqual(note.departed_list, ["Николая"])
        self.assertEqual(note.kind, Commemoration.Kind.LITURGY)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["office@example.org"])
        self.assertIn("(из приложения)", mail.outbox[0].subject)
        self.assertEqual(note.language, "ru")
        self.assertIsNone(resp.json()["first_service_date"])

    def test_a_sorokoust_is_accepted_and_a_made_up_kind_is_not(self):
        resp = self.post("commemorations", dict(NAMES, kind="sorokoust"))
        note = Commemoration.objects.get(pk=resp.json()["id"])
        self.assertEqual(note.kind, "sorokoust")
        # Counted from the day it is handed in, as on the site.
        self.assertIsNotNone(note.first_service_date)
        self.assertEqual(resp.json()["first_service_date"], note.first_service_date.isoformat())
        self.assertEqual(resp.json()["last_service_date"], note.last_service_date.isoformat())
        resp = self.post("commemorations", dict(NAMES, kind="forever"))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("kind", resp.json()["errors"])

    def test_no_names_is_refused_with_the_forms_reason(self):
        resp = self.post("commemorations", {"requester_name": "Мария", "email": "m@example.org"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("__all__", resp.json()["errors"])
        self.assertFalse(Commemoration.objects.exists())

    def test_a_way_to_reach_the_sender_is_required(self):
        resp = self.post("commemorations", {"living_names": ["Анны"]})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Commemoration.objects.exists())

    def test_the_next_liturgy_is_given_back(self):
        day = timezone.localdate() + timedelta(days=2)
        entry = ServiceDay.objects.create(date=day)
        ServiceItem.objects.create(day=entry, time=time(9, 30),
                                   service_type=ServiceType.objects.create(name="Литургия"))
        self.assertEqual(self.post("commemorations", NAMES).json()["next_liturgy"], day.isoformat())

    def test_a_failed_letter_does_not_lose_the_names(self):
        with patch("api.views._notify_commemoration", side_effect=RuntimeError("smtp down")):
            resp = self.post("commemorations", NAMES)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Commemoration.objects.exists())

    def test_not_json_is_refused(self):
        resp = self.client.post(reverse("api:commemorations"), data="names=x",
                                content_type="application/x-www-form-urlencoded")
        self.assertEqual(resp.status_code, 400)
        resp = self.client.post(reverse("api:commemorations"), data="[1, 2]",
                                content_type="application/json")
        self.assertEqual(resp.status_code, 400)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(reverse("api:commemorations")).status_code, 405)

    def test_errors_follow_the_language(self):
        ru = self.post("commemorations", {"requester_name": "x"}).json()
        self.assertEqual(ru["error"], "Проверьте, пожалуйста, форму.")
        self.assertTrue(self.post("commemorations", {"requester_name": "x"}, lang="en").json()["error"])

    @override_settings(MOBILE_APP_KEY="secret")
    def test_the_app_key_is_required_when_set(self):
        self.assertEqual(self.post("commemorations", NAMES).status_code, 403)
        self.assertEqual(self.post("commemorations", NAMES, HTTP_X_APP_KEY="wrong").status_code, 403)
        self.assertEqual(self.post("commemorations", NAMES, HTTP_X_APP_KEY="secret").status_code, 200)

    def test_rate_limited_per_address(self):
        codes = [self.post("commemorations", NAMES).status_code for _ in range(12)]
        self.assertEqual(codes[:10], [200] * 10)
        self.assertEqual(codes[10:], [429, 429])

    def test_the_limit_counts_the_visitor_behind_the_tunnel(self):
        for _ in range(10):
            self.post("commemorations", NAMES, REMOTE_ADDR="172.18.0.4",
                      HTTP_CF_CONNECTING_IP="9.9.9.9")
        blocked = self.post("commemorations", NAMES, REMOTE_ADDR="172.18.0.4",
                            HTTP_CF_CONNECTING_IP="9.9.9.9")
        other = self.post("commemorations", NAMES, REMOTE_ADDR="172.18.0.4",
                          HTTP_CF_CONNECTING_IP="8.8.8.8")
        self.assertEqual((blocked.status_code, other.status_code), (429, 200))

    def test_a_forged_header_from_outside_buys_nothing(self):
        for i in range(10):
            self.post("commemorations", NAMES, REMOTE_ADDR="8.8.4.4",
                      HTTP_CF_CONNECTING_IP=f"9.9.9.{i}")
        resp = self.post("commemorations", NAMES, REMOTE_ADDR="8.8.4.4",
                         HTTP_CF_CONNECTING_IP="9.9.9.99")
        self.assertEqual(resp.status_code, 429)


# ── treba requests ──────────────────────────────────────────────────────────

class ServiceRequestTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        site = SiteSettings.get_solo()
        site.email = "office@example.org"
        site.save()

    def test_a_moleben_needs_names(self):
        resp = self.post("service_requests", {"service_type": "moleben", "email": "a@example.org"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("names", resp.json()["errors"])
        self.assertFalse(ServiceRequest.objects.exists())

    def test_a_house_blessing_needs_an_address(self):
        resp = self.post("service_requests", {"service_type": "house_blessing",
                                              "phone": "555-0100"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("address", resp.json()["errors"])

    def test_a_house_blessing_is_saved_and_both_letters_go(self):
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.post("service_requests", {
                "service_type": "house_blessing", "requester_name": "Иван",
                "email": "ivan@example.org", "address": "1 Example Street",
                "preferred_date": (timezone.localdate() + timedelta(days=7)).isoformat(),
            }, lang="en")
        self.assertEqual(resp.status_code, 200, resp.content)
        saved = ServiceRequest.objects.get(pk=resp.json()["id"])
        self.assertEqual(saved.address, "1 Example Street")
        self.assertEqual(saved.language, "en")
        self.assertEqual(sorted(m.to[0] for m in mail.outbox),
                         ["ivan@example.org", "office@example.org"])

    def test_names_may_come_as_a_list(self):
        resp = self.post("service_requests", {"service_type": "panikhida", "phone": "555-0100",
                                              "names": ["Николая", "Марии"]})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(ServiceRequest.objects.get().names, "Николая\nМарии")

    def test_listed_and_described(self):
        self.assertIn("service-requests", self.get("index").json()["endpoints"])
        data = self.get("service_types").json()
        self.assertTrue(data["requests_open"])
        kinds = {t["key"]: t for t in data["request_types"]}
        self.assertTrue(kinds["house_blessing"]["needs_address"])
        self.assertTrue(kinds["moleben"]["needs_names"])
        self.assertFalse(kinds["baptism"]["needs_names"])
        self.assertEqual(kinds["moleben"]["label"], "Молебен")

    def test_without_the_form_the_endpoint_says_so(self):
        with patch("api.views._service_request_tools", return_value=None):
            resp = self.post("service_requests", {"service_type": "moleben"})
            self.assertEqual(resp.status_code, 404)
            self.assertNotIn("service-requests", self.get("index").json()["endpoints"])
            self.assertFalse(self.get("service_types").json()["requests_open"])

    def test_the_sites_anti_bot_fields_are_filled_for_the_app(self):
        from commemorations.forms import CommemorationForm, ServiceRequestForm

        fields = views._anti_bot_fields(ServiceRequestForm)
        self.assertEqual(fields["website"], "")
        self.assertTrue(fields["ts"])           # signed, as the site's form expects
        note_fields = views._anti_bot_fields(CommemorationForm)
        self.assertLess(float(note_fields["form_timestamp"]), timezone.now().timestamp() - 30)


# ── phones ──────────────────────────────────────────────────────────────────

class DeviceTests(ApiTestCase):
    def test_register_update_and_forget(self):
        resp = self.post("devices", {"token": TOKEN, "platform": "android", "lang": "en",
                                     "topics": {"services": False}})
        self.assertTrue(resp.json()["created"])
        device = Device.objects.get()
        self.assertEqual((device.platform, device.lang), ("android", "en"))
        self.assertFalse(device.services)
        self.assertTrue(device.announcements)

        again = self.post("devices", {"token": TOKEN, "lang": "ru"}).json()
        self.assertFalse(again["created"])
        self.assertFalse(again["topics"]["services"])  # untouched topics stay as they were
        self.assertEqual(Device.objects.get().lang, "ru")

        self.post("devices", {"token": TOKEN}, method="delete")
        self.assertFalse(Device.objects.get().is_active)

    def test_russian_is_the_default_language(self):
        self.post("devices", {"token": TOKEN, "lang": "de"})
        self.assertEqual(Device.objects.get().lang, "ru")

    def test_a_bad_token_is_refused(self):
        resp = self.post("devices", {"token": "not-a-token"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("token", resp.json()["errors"])
        self.assertFalse(Device.objects.exists())

    def test_a_returning_phone_is_switched_back_on(self):
        Device.objects.create(token=TOKEN, is_active=False, last_error="DeviceNotRegistered")
        self.post("devices", {"token": TOKEN})
        device = Device.objects.get()
        self.assertTrue(device.is_active)
        self.assertEqual(device.last_error, "")

    def test_its_own_limit(self):
        codes = [self.post("devices", {"token": TOKEN}).status_code for _ in range(31)]
        self.assertEqual(codes[-1], 429)
        self.assertEqual(set(codes[:30]), {200})
