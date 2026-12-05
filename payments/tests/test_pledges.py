"""Pledges kept per year: the model's year and annual total, the online form
and its thank-you page, the admin's totals, and the pledges API paper cards
are entered through. Ported from St Nina's main/tests_pledges.py and
PledgeThanksTests; the pledge letters are not ported."""
import hashlib
import json
import time
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.utils import translation

from payments import views
from payments.forms import PledgeForm
from payments.models import PaymentSettings, PledgeSubmission, campaign_year

API_TOKEN = "test-token-for-the-pledges-api"
API_TOKEN_SHA = hashlib.sha256(API_TOKEN.encode()).hexdigest()
URL = "/payments/api/pledges/"
# The admin's templates use {% static %}; the manifest exists only after
# collectstatic, so admin pages are rendered with plain static storage.
PLAIN_STATIC = {**settings.STORAGES, "staticfiles": {
    "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}}


def make(**kwargs):
    fields = {"first_name": "Анна", "last_name": "Тестова", "amount": Decimal("10"),
              "frequency": "weekly", "year": 2027}
    fields.update(kwargs)
    return PledgeSubmission.objects.create(**fields)


def form_data(**overrides):
    data = {"first_name": "Иван", "last_name": "Тестов", "email": "a@example.com",
            "amount": "100", "frequency": "monthly", "method": "zelle", "agree": "on",
            "form_timestamp": str(time.time() - 30), "website": ""}
    data.update(overrides)
    return data


class PledgeModelTests(TestCase):

    def test_annual_total_is_worked_out_for_each_frequency(self):
        self.assertEqual(make(amount=Decimal("50"), frequency="weekly").annual_total,
                         Decimal("2600"))
        self.assertEqual(make(amount=Decimal("200"), frequency="monthly").annual_total,
                         Decimal("2400"))
        self.assertEqual(make(amount=Decimal("2000"), frequency="annually").annual_total,
                         Decimal("2000"))

    def test_a_written_annual_total_is_kept(self):
        pledge = make(amount=Decimal("50"), frequency="weekly", annual_total=Decimal("2500"))
        pledge.refresh_from_db()
        self.assertEqual(pledge.annual_total, Decimal("2500"))

    def test_a_new_pledge_gets_the_campaign_year(self):
        pledge = PledgeSubmission.objects.create(
            first_name="А", last_name="Б", amount=Decimal("5"), frequency="monthly")
        self.assertEqual(pledge.year, campaign_year())
        self.assertEqual(pledge.source, PledgeSubmission.SOURCE_ONLINE)

    def test_campaign_year_follows_the_calendar(self):
        # November and December pledge for the coming year
        self.assertEqual(campaign_year(date(2027, 3, 1)), 2027)
        self.assertEqual(campaign_year(date(2027, 10, 31)), 2027)
        self.assertEqual(campaign_year(date(2027, 11, 2)), 2028)
        self.assertEqual(campaign_year(date(2026, 12, 31)), 2027)

    def test_the_office_can_set_the_campaign_year(self):
        config = PaymentSettings.get_solo()
        config.pledge_year = 2030
        config.save()
        self.assertEqual(campaign_year(date(2027, 3, 1)), 2030)
        pledge = PledgeSubmission.objects.create(
            first_name="А", last_name="Б", amount=Decimal("5"), frequency="monthly")
        self.assertEqual(pledge.year, 2030)

    def test_help_with_labels(self):
        pledge = make(help_with=["choir", "cleaning"], help_other="Сад")
        with translation.override("ru"):
            self.assertEqual(pledge.help_with_labels, ["Хор", "Уборка храма", "Сад"])


class PledgeFormTests(TestCase):

    def test_the_online_form_still_needs_an_email(self):
        form = PledgeForm(form_data(email=""))
        self.assertFalse(form.is_valid())
        self.assertIn("email", form.errors)

    def test_the_online_form_offers_only_its_own_methods(self):
        keys = [key for key, _ in PledgeForm().fields["method"].choices]
        self.assertNotIn("bank_autopay", keys)
        self.assertNotIn("online", keys)
        self.assertFalse(PledgeForm(form_data(method="bank_autopay")).is_valid())

    def test_the_pledge_must_be_accepted(self):
        form = PledgeForm(form_data(agree=""))
        self.assertFalse(form.is_valid())
        self.assertIn("agree", form.errors)

    def test_bots_are_turned_away(self):
        self.assertFalse(PledgeForm(form_data(website="http://spam.example")).is_valid())
        self.assertFalse(PledgeForm(form_data(form_timestamp=str(time.time()))).is_valid())
        self.assertFalse(PledgeForm(form_data(form_timestamp="soon")).is_valid())

    def test_an_amount_under_a_dollar_is_refused(self):
        self.assertFalse(PledgeForm(form_data(amount="0.50")).is_valid())

    @override_settings(OFFICE_EMAIL="office@example.com")
    def test_an_online_pledge_is_stamped_with_year_source_and_total(self):
        self.client.post("/pledge/", form_data())
        pledge = PledgeSubmission.objects.get()
        self.assertEqual(pledge.year, campaign_year())
        self.assertEqual(pledge.source, "online")
        self.assertEqual(pledge.annual_total, Decimal("1200"))

    def test_closed_pledges_show_no_form(self):
        config = PaymentSettings.get_solo()
        config.pledges_open = False
        config.save()
        response = self.client.get("/pledge/")
        self.assertContains(response, "не принимаются")
        self.assertNotContains(response, 'name="amount"')
        self.client.post("/pledge/", form_data())
        self.assertFalse(PledgeSubmission.objects.exists())


@override_settings(OFFICE_EMAIL="office@example.com")
class PledgeThanksTests(TestCase):
    """After a pledge is sent: a page of its own, not a banner under the form
    (on a phone a message far below the fold read as nothing happening)."""

    def test_sending_a_pledge_leads_to_the_thank_you_page(self):
        response = self.client.post("/pledge/", form_data())
        self.assertRedirects(response, "/pledge/thank-you/")
        html = self.client.get("/pledge/thank-you/").content.decode()
        self.assertIn("Спасибо, Иван!", html)
        self.assertIn("$100,00", html)
        self.assertIn("Ежемесячно", html)
        self.assertIn("Zelle", html)
        self.assertIn("Что дальше", html)
        self.assertIn("noindex", html)
        # the office is still told
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["office@example.com"])
        self.assertIn("Новое обещание: Иван Тестов", mail.outbox[0].subject)

    def test_the_english_form_leads_to_the_english_thank_you_page(self):
        response = self.client.post("/en/pledge/", form_data())
        self.assertRedirects(response, "/en/pledge/thank-you/")

    def test_the_amount_is_never_shown_to_anybody_else(self):
        """Which pledge is kept in the sender's session, not in the URL."""
        self.client.post("/pledge/", form_data())
        html = Client().get("/pledge/thank-you/").content.decode()
        self.assertIn("Спасибо!", html)
        self.assertNotIn("$100,00", html)
        self.assertNotIn("Спасибо, Иван", html)

    def test_after_an_hour_the_page_forgets_the_details(self):
        self.client.post("/pledge/", form_data())
        later = time.time() + views.PLEDGE_THANKS_SECONDS + 1
        with patch("payments.views.time.time", return_value=later):
            html = self.client.get("/pledge/thank-you/").content.decode()
        self.assertNotIn("$100,00", html)

    def test_a_form_with_errors_still_comes_back_to_the_form(self):
        response = self.client.post("/pledge/", form_data(email="nope"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(PledgeSubmission.objects.exists())

    def test_the_form_page_renders(self):
        response = self.client.get("/pledge/")
        self.assertContains(response, 'name="agree"')
        self.assertContains(response, 'name="website"')
        self.assertContains(response, "/static/css/payments.css")
        self.assertContains(response, f"Обещание на {campaign_year()} год")


@override_settings(STORAGES=PLAIN_STATIC)
class PledgeAdminTests(TestCase):

    def setUp(self):
        user = get_user_model().objects.create_superuser("boss", "b@example.com", "pw")
        self.client.force_login(user)
        make(first_name="Н", amount=Decimal("50"), frequency="weekly", year=2027,
             source="paper")
        make(first_name="М", amount=Decimal("200"), frequency="monthly", year=2027)
        make(first_name="Г", amount=Decimal("1000"), frequency="annually", year=2026)

    def test_changelist_totals_per_year(self):
        response = self.client.get("/admin/payments/pledgesubmission/")
        self.assertEqual(response.status_code, 200)
        totals = response.context["pledge_totals"]
        self.assertEqual(totals["count"], 3)
        self.assertEqual(totals["total"], Decimal("6000"))
        by_year = {row["year"]: row for row in totals["years"]}
        self.assertEqual(by_year[2027]["count"], 2)
        self.assertEqual(by_year[2027]["total"], Decimal("5000"))
        self.assertEqual(by_year[2027]["paper"], 1)
        self.assertEqual(by_year[2026]["total"], Decimal("1000"))
        self.assertContains(response, "Итоги обещаний")

    def test_filtering_a_year_totals_that_year_only(self):
        response = self.client.get("/admin/payments/pledgesubmission/?year=2027")
        totals = response.context["pledge_totals"]
        self.assertEqual([row["year"] for row in totals["years"]], [2027])
        self.assertEqual(totals["total"], Decimal("5000"))

    def test_add_form_saves_help_with_checkboxes(self):
        response = self.client.post("/admin/payments/pledgesubmission/add/", {
            "year": "2025", "source": "paper", "first_name": "П", "last_name": "К",
            "co_signers": "", "email": "", "phone": "", "address": "1 Test St",
            "amount": "25", "frequency": "weekly", "annual_total": "",
            "method": "bank_autopay", "start_date": "", "signed_on": "2024-11-20",
            "help_with": ["choir", "coffee_hour"], "help_other": "", "notes": "",
        })
        self.assertEqual(response.status_code, 302, getattr(response, "context", None)
                         and response.context["adminform"].form.errors)
        pledge = PledgeSubmission.objects.get(first_name="П")
        self.assertEqual(pledge.help_with, ["choir", "coffee_hour"])
        self.assertEqual(pledge.annual_total, Decimal("1300"))
        self.assertEqual(pledge.email, "")

    def test_change_form_opens(self):
        pledge = make(help_with=["choir"])
        response = self.client.get(f"/admin/payments/pledgesubmission/{pledge.pk}/change/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Бумажная карточка")

    def test_the_settings_page_opens_and_the_list_leads_to_it(self):
        response = self.client.get("/admin/payments/paymentsettings/")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(response["Location"]).status_code, 200)

    def test_the_donation_admin_pages_open(self):
        for url in ("/admin/payments/donationrecord/", "/admin/payments/paymentattempt/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)


@override_settings(PLEDGES_API_TOKEN_SHA256=API_TOKEN_SHA)
class PledgesApiTests(TestCase):
    CARD = {
        "year": 2027, "source": "paper", "first_name": "Карточка", "last_name": "Тестовая",
        "co_signers": "Второй Человек", "email": "", "phone": "000-000-0000",
        "address": "1 Test St, Town, FL 00000", "amount": 50, "frequency": "weekly",
        "annual_total": "2600", "method": "online", "start_date": "2026-12-01",
        "signed_on": "2026-11-22", "help_with": ["festival", "choir"],
        "notes": "Также отмечено: чек",
    }

    def post(self, data, token=API_TOKEN):
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
        return self.client.post(URL, json.dumps(data), content_type="application/json",
                                **headers)

    def get(self, query=""):
        return self.client.get(URL + query, HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")

    def test_token_is_required(self):
        self.assertEqual(self.post(self.CARD, token=None).status_code, 401)
        self.assertEqual(self.post(self.CARD, token="wrong").status_code, 401)
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(PledgeSubmission.objects.count(), 0)

    @override_settings(PLEDGES_API_TOKEN_SHA256="")
    def test_blank_hash_switches_it_off(self):
        self.assertEqual(self.post(self.CARD).status_code, 401)

    def test_other_methods_are_refused(self):
        response = self.client.delete(URL, HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")
        self.assertEqual(response.status_code, 405)
        self.assertEqual(response["Allow"], "GET, POST")

    def test_it_is_outside_the_language_prefix_and_needs_no_csrf(self):
        response = Client(enforce_csrf_checks=True).post(
            URL, json.dumps(self.CARD), content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get("/en" + URL).status_code, 404)

    def test_dry_run_writes_nothing(self):
        response = self.post({**self.CARD, "dry_run": True})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["dry_run"])
        self.assertFalse(data["created"])
        self.assertEqual(data["pledge"]["annual_total"], "2600.00")
        self.assertEqual(data["pledge"]["help_with"], ["festival", "choir"])
        self.assertIsNone(data["pledge"]["id"])
        self.assertEqual(PledgeSubmission.objects.count(), 0)

    def test_create_then_list_by_year(self):
        response = self.post(self.CARD)
        self.assertEqual(response.status_code, 201, response.content)
        data = response.json()
        pledge = PledgeSubmission.objects.get(pk=data["pledge"]["id"])
        self.assertEqual(pledge.year, 2027)
        self.assertEqual(pledge.source, "paper")
        self.assertEqual(pledge.co_signers, "Второй Человек")
        self.assertEqual(pledge.signed_on, date(2026, 11, 22))
        self.assertEqual(pledge.start_date, date(2026, 12, 1))
        self.assertEqual(pledge.annual_total, Decimal("2600"))
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["year_totals"], [{"year": 2027, "count": 1,
                                                "annual_total": "2600.00"}])
        self.assertTrue(data["pledge"]["admin_url"].endswith(
            f"/admin/payments/pledgesubmission/{pledge.pk}/change/"))
        make(year=2026)
        listed = self.get("?year=2027").json()
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["pledges"][0]["last_name"], "Тестовая")
        everything = self.get().json()
        self.assertEqual([row["year"] for row in everything["totals"]], [2027, 2026])
        self.assertIn("bank_autopay", everything["choices"]["method"])
        self.assertEqual(self.get("?year=soon").status_code, 400)

    def test_the_same_household_twice_is_a_409(self):
        self.assertEqual(self.post(self.CARD).status_code, 201)
        again = self.post({**self.CARD, "first_name": "карточка"})
        self.assertEqual(again.status_code, 409)
        self.assertIn("existing_id", again.json())
        self.assertEqual(self.post({**self.CARD, "allow_duplicate": True}).status_code, 201)
        # another year is another pledge
        self.assertEqual(self.post({**self.CARD, "year": 2026}).status_code, 201)

    def test_defaults_and_computed_total(self):
        response = self.post({"first_name": "А", "last_name": "Б", "amount": "200",
                              "frequency": "monthly"})
        self.assertEqual(response.status_code, 201, response.content)
        pledge = response.json()["pledge"]
        self.assertEqual(pledge["year"], campaign_year())
        self.assertEqual(pledge["source"], "paper")
        self.assertEqual(pledge["method"], "check")
        self.assertEqual(pledge["annual_total"], "2400.00")

    def test_a_differing_written_total_is_kept_with_a_warning(self):
        response = self.post({**self.CARD, "annual_total": "2500"})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["pledge"]["annual_total"], "2500.00")
        self.assertEqual(len(response.json()["warnings"]), 1)

    def test_bad_input_is_a_400(self):
        for bad in ({**self.CARD, "frequency": "daily"},
                    {**self.CARD, "help_with": ["juggling"]},
                    {**self.CARD, "help_with": 5},
                    {**self.CARD, "amount": "-5"},
                    {**self.CARD, "signed_on": "22/11/2026"},
                    {**self.CARD, "favourite_colour": "blue"},
                    {**self.CARD, "dry_run": "perhaps"},
                    {k: v for k, v in self.CARD.items() if k != "last_name"}):
            response = self.post(bad)
            self.assertEqual(response.status_code, 400, bad)
        for body in ("not json", "[1]"):
            response = self.client.post(URL, body, content_type="application/json",
                                        HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")
            self.assertEqual(response.status_code, 400, body)
        self.assertEqual(PledgeSubmission.objects.count(), 0)

    def test_form_encoded_help_with_as_commas(self):
        response = self.client.post(URL, {
            "first_name": "Ф", "last_name": "Г", "amount": "10", "frequency": "weekly",
            "help_with": "choir, cleaning", "dry_run": "true",
        }, HTTP_AUTHORIZATION=f"Bearer {API_TOKEN}")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["pledge"]["help_with"], ["choir", "cleaning"])

    def test_nothing_is_emailed(self):
        self.post(self.CARD)
        self.assertEqual(mail.outbox, [])
