"""Пожертвования к запискам онлайн: что видно на странице и стык с оплатой.

Списание денег — дело участка payments (/donate/pay/); здесь проверяется
то, за что отвечает раздел записок: прайс, проверка до оплаты
(check_offering) и запись после неё (record_offering). Square в этих
тестах не вызывается вовсе.
"""

import time
from decimal import Decimal
from pathlib import Path

from django.contrib.sessions.middleware import SessionMiddleware
from django.contrib.staticfiles import finders
from django.core import mail
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from . import offerings
from .models import Commemoration, NoteOffering, Offering

Purpose = Offering.Purpose

SQUARE = dict(
    SQUARE_APPLICATION_ID="sandbox-app-id",
    SQUARE_LOCATION_ID="location-id",
    SQUARE_ENVIRONMENT="sandbox",
    DONATION_MIN_AMOUNT=5,
    OFFICE_EMAIL="office@example.com",
)


def note_payload(**overrides):
    data = {
        "kind": Commemoration.Kind.LITURGY,
        "requester_name": "Анна",
        "email": "anna@example.com",
        "phone": "",
        "living_names": "Марии",
        "departed_names": "",
        "notes": "",
        "website": "",
        "form_timestamp": str(time.time() - 30),
    }
    data.update(overrides)
    return data


def pay_data(**overrides):
    """JSON, который скрипт страницы шлёт на /donate/pay/."""
    data = {
        "source_id": "cnon:card-nonce-ok",
        "frequency": "one-time",
        "requester_name": "Анна",
        "requester_email": "anna@example.com",
        "requester_phone": "",
        "living_names": "Марии\nИоанна",
        "departed_names": "Елены",
        "notes": "",
    }
    data.update(overrides)
    return data


def pay_request(session_note=None):
    request = RequestFactory().post("/donate/pay/")
    SessionMiddleware(lambda r: None).process_request(request)
    if session_note is not None:
        request.session[offerings.SESSION_KEY] = session_note.pk
    return request


class PriceListMixin:
    def setUp(self):
        super().setUp()
        self.too_small = Offering.objects.create(
            title="За записку", purpose=Purpose.COMMEMORATION, amount=2)
        self.suggested = Offering.objects.create(
            title="За записку", purpose=Purpose.COMMEMORATION, amount=15)
        self.prosphora = Offering.objects.create(
            title="Просфора", purpose=Purpose.PROSPHORA, amount=4)
        self.sorokoust = Offering.objects.create(
            title="Сорокоуст", purpose=Purpose.SOROCOUST, amount=50, max_names=3)


class WithoutSquareTests(PriceListMixin, TestCase):
    def test_the_notes_page_is_as_before(self):
        response = self.client.get(reverse("commemorations:submit"))
        self.assertIsNone(response.context["offering"])
        self.assertNotContains(response, "data-offering")
        self.assertNotContains(response, "squarecdn")
        self.assertContains(response, 'type="submit"')

    def test_the_receipt_offers_nothing_to_pay(self):
        self.client.post(reverse("commemorations:submit"), note_payload())
        note = Commemoration.objects.get()
        response = self.client.get(reverse("commemorations:accepted", args=[note.pk]))
        self.assertNotContains(response, "data-offering")


@override_settings(**SQUARE)
class OfferingBlockTests(PriceListMixin, TestCase):
    def _page(self):
        return self.client.get(reverse("commemorations:submit"))

    def _chips(self, response):
        return response.context["offering"]["chips"]

    def test_nothing_is_offered_below_the_minimum_but_fixed_prices_stay(self):
        chips = self._chips(self._page())
        amounts = {(c["purpose"], c["amount"]) for c in chips if not c["other"]}
        self.assertNotIn((Purpose.COMMEMORATION, "2"), amounts)
        self.assertIn((Purpose.COMMEMORATION, "15"), amounts)
        self.assertIn((Purpose.PROSPHORA, "4"), amounts)
        self.assertIn((Purpose.SOROCOUST, "50"), amounts)
        body = self._page().content.decode()
        self.assertNotIn('data-amount="2"', body)
        self.assertIn('min="5"', body)
        self.assertIn("от $5", body)

    def test_a_sorokoust_with_its_own_price_shows_only_that_price(self):
        chips = self._chips(self._page())
        by_purpose = {c["purpose"]: c for c in chips if not c["other"]}
        self.assertEqual(by_purpose[Purpose.SOROCOUST]["kinds"], "sorokoust")
        self.assertEqual(by_purpose[Purpose.SOROCOUST]["max_names"], 3)
        self.assertEqual(by_purpose[Purpose.COMMEMORATION]["kinds"], "liturgy")
        self.assertEqual(by_purpose[Purpose.PROSPHORA]["title"], "Просфора")

    def test_without_a_sorokoust_price_the_general_amounts_serve_both_kinds(self):
        self.sorokoust.delete()
        chips = self._chips(self._page())
        self.assertTrue(all(c["kinds"] == "liturgy sorokoust" for c in chips))

    def test_the_last_chip_is_any_amount(self):
        chips = self._chips(self._page())
        self.assertTrue(chips[-1]["other"])
        self.assertEqual(chips[-1]["purpose"], Purpose.COMMEMORATION)

    def test_apple_pay_is_hidden_until_square_allows_it(self):
        body = self._page().content.decode()
        self.assertEqual(body.count('<div class="offering__wallet" hidden>'), 1)
        self.assertIn('class="offering__apple-pay"', body)
        self.assertIn("https://sandbox.web.squarecdn.com/v1/square.js", body)

    @override_settings(SQUARE_ENVIRONMENT="production")
    def test_production_uses_the_live_sdk(self):
        body = self._page().content.decode()
        self.assertIn("https://web.squarecdn.com/v1/square.js", body)
        self.assertNotIn("sandbox.web.squarecdn.com", body)

    def test_the_script_is_told_where_and_how_to_pay(self):
        config = self._page().context["offering"]["config"]
        self.assertEqual(config["payUrl"], "/donate/pay/")
        self.assertEqual(config["appId"], "sandbox-app-id")
        self.assertEqual(config["locationId"], "location-id")
        self.assertEqual(config["minAmount"], 5)
        self.assertEqual(config["fixedPurposes"], ["prosphora", "sorocoust_40"])
        self.assertEqual(config["acceptedUrl"], reverse("commemorations:accepted_latest"))
        self.assertEqual(config["noteId"], "")
        self.assertIn('id="offering-config"', self._page().content.decode())

    def test_the_plain_submit_button_stays(self):
        response = self._page()
        self.assertContains(response, "Можно подать записку и без пожертвования")
        self.assertContains(response, 'type="submit"')

    def test_the_payment_script_tokenizes_card_and_apple_pay(self):
        script = Path(finders.find("js/commemorations.js")).read_text(encoding="utf-8")
        for piece in ("payments.card()", "card.tokenize()", "payments.applePay(paymentRequest)",
                      "paymentRequest.update(", "applePay.tokenize()", "source_id:",
                      "sorocoust_living_names", "commemoration_submission_id",
                      "'X-CSRFToken'"):
            with self.subTest(piece=piece):
                self.assertIn(piece, script)

    def test_inactive_prices_are_not_shown(self):
        self.prosphora.is_active = False
        self.prosphora.save()
        purposes = {c["purpose"] for c in self._chips(self._page())}
        self.assertNotIn(Purpose.PROSPHORA, purposes)


class MinimumTests(TestCase):
    @override_settings(DONATION_MIN_AMOUNT=7)
    def test_the_minimum_comes_from_settings(self):
        self.assertEqual(offerings.min_amount(), 7)

    @override_settings(DONATION_MIN_AMOUNT="junk")
    def test_a_broken_minimum_falls_back_to_five(self):
        self.assertEqual(offerings.min_amount(), 5)

    @override_settings(SQUARE_APPLICATION_ID="app", SQUARE_LOCATION_ID="")
    def test_square_needs_both_ids(self):
        self.assertFalse(offerings.square_config()["enabled"])


@override_settings(**SQUARE)
class CheckOfferingTests(PriceListMixin, TestCase):
    def _check(self, purpose, dollars, request=None, **data):
        return offerings.check_offering(
            request or pay_request(), pay_data(**data),
            purpose=purpose, amount_cents=int(dollars * 100),
        )

    def test_a_sorokoust_is_held_to_its_price(self):
        error = self._check(Purpose.SOROCOUST, 20)
        self.assertIn("$50", error)
        self.assertEqual(self._check(Purpose.SOROCOUST, 50), "")

    def test_a_sorokoust_limits_names_to_its_price(self):
        error = self._check(Purpose.SOROCOUST, 50, sorocoust_living_names="А\nБ\nВ\nГ")
        self.assertIn("не больше 3", error)

    def test_a_purpose_without_a_price_is_not_taken_online(self):
        self.sorokoust.delete()
        self.assertIn("пока не принимается", self._check(Purpose.SOROCOUST, 50))

    def test_a_chosen_amount_needs_the_minimum(self):
        self.assertIn("$5", self._check(Purpose.COMMEMORATION, 2))
        self.assertEqual(self._check(Purpose.COMMEMORATION, 5), "")
        self.assertEqual(self._check(Purpose.COMMEMORATION, 23.5), "")

    def test_a_fixed_price_below_the_minimum_is_still_accepted(self):
        self.assertEqual(self._check(Purpose.PROSPHORA, 4), "")

    def test_a_fixed_price_is_held_exactly(self):
        error = self._check(Purpose.PROSPHORA, 5)
        self.assertIn("Просфора — $4", error)

    def test_names_are_required_without_a_note_from_this_session(self):
        error = self._check(Purpose.PROSPHORA, 4, living_names="", departed_names="")
        self.assertIn("хотя бы одно имя", error)

    def test_a_contact_is_required_as_on_the_form(self):
        error = self._check(Purpose.COMMEMORATION, 10, requester_email="", requester_phone="")
        self.assertIn("e-mail или телефон", error)

    def test_an_unknown_purpose_is_refused(self):
        self.assertTrue(self._check("general", 10))

    def test_a_note_from_this_session_needs_no_names(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        error = self._check(
            Purpose.PROSPHORA, 4, request=pay_request(session_note=note),
            living_names="", departed_names="", commemoration_submission_id=note.pk,
        )
        self.assertEqual(error, "")

    def test_someone_elses_note_number_opens_nothing(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        error = self._check(
            Purpose.PROSPHORA, 4, living_names="", departed_names="",
            commemoration_submission_id=note.pk,
        )
        self.assertIn("хотя бы одно имя", error)

    def test_a_sorokoust_offering_needs_a_sorokoust_note(self):
        note = Commemoration.objects.create(living_names="Марии")
        error = self._check(
            Purpose.SOROCOUST, 50, request=pay_request(session_note=note),
            commemoration_submission_id=note.pk,
        )
        self.assertIn("не как сорокоуст", error)


@override_settings(**SQUARE)
class RecordOfferingTests(PriceListMixin, TestCase):
    def _record(self, purpose, dollars, request=None, **data):
        request = request or pay_request()
        with self.captureOnCommitCallbacks(execute=True):
            note = offerings.record_offering(
                request, pay_data(**data), purpose=purpose,
                amount_cents=int(dollars * 100), payment_id="square-payment-1",
            )
        return note, request

    def test_a_paid_sorokoust_becomes_a_note_with_its_span(self):
        note, request = self._record(
            Purpose.SOROCOUST, 50,
            sorocoust_living_names="Марии\nИоанна", sorocoust_departed_names="Елены",
        )
        self.assertEqual(note.kind, Commemoration.Kind.SOROKOUST)
        self.assertEqual(note.total_liturgies, 40)
        self.assertEqual(note.living_list, ["Марии", "Иоанна"])
        self.assertIsNotNone(note.first_service_date)
        self.assertIsNotNone(note.last_service_date)
        offering = note.offerings.get()
        self.assertEqual(offering.purpose, Purpose.SOROCOUST)
        self.assertEqual(offering.amount, Decimal("50.00"))
        self.assertEqual(offering.payment_id, "square-payment-1")
        self.assertEqual(offering.title, "Сорокоуст")
        self.assertEqual(request.session[offerings.SESSION_KEY], note.pk)

    def test_the_office_is_told_once_with_the_offering(self):
        self._record(Purpose.PROSPHORA, 4)
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, ["office@example.com"])
        self.assertIn("с пожертвованием онлайн", letter.subject)
        self.assertIn("Пожертвование: Просфора — $4", letter.body)
        self.assertEqual(letter.reply_to, ["anna@example.com"])

    def test_a_chosen_amount_is_recorded_without_a_title(self):
        note, _ = self._record(Purpose.COMMEMORATION, 12.5)
        offering = note.offerings.get()
        self.assertEqual(offering.title, "")
        self.assertEqual(offering.amount, Decimal("12.50"))
        self.assertEqual(note.kind, Commemoration.Kind.LITURGY)

    def test_an_offering_on_the_receipt_joins_the_note_just_submitted(self):
        note = Commemoration.objects.create(requester_name="Анна", living_names="Марии")
        same, _ = self._record(
            Purpose.PROSPHORA, 4, request=pay_request(session_note=note),
            living_names="", departed_names="", commemoration_submission_id=note.pk,
        )
        self.assertEqual(same.pk, note.pk)
        self.assertEqual(Commemoration.objects.count(), 1)
        self.assertEqual(NoteOffering.objects.get().note, note)
        self.assertEqual(len(mail.outbox), 0)   # о записке канцелярия уже знает

    def test_someone_elses_note_is_never_written_to(self):
        other = Commemoration.objects.create(requester_name="Пётр", living_names="Петра")
        note, _ = self._record(Purpose.PROSPHORA, 4, commemoration_submission_id=other.pk)
        self.assertNotEqual(note.pk, other.pk)
        self.assertFalse(other.offerings.exists())

    def test_names_survive_even_if_they_would_not_pass_the_form(self):
        # Деньги уже списаны — имена не должны пропасть из-за проверки.
        many = "\n".join(f"Имя{n}" for n in range(100))
        note, _ = self._record(Purpose.COMMEMORATION, 10, living_names=many)
        self.assertEqual(len(note.living_list), 100)

    def test_the_receipt_page_shows_what_was_given(self):
        note, request = self._record(Purpose.PROSPHORA, 4)
        session = self.client.session
        session[offerings.SESSION_KEY] = note.pk
        session.save()
        response = self.client.get(reverse("commemorations:accepted", args=[note.pk]))
        self.assertContains(response, "Пожертвование получено: Просфора — $4")
        self.assertNotContains(response, "data-offering")


@override_settings(**SQUARE)
class ReceiptOfferingTests(PriceListMixin, TestCase):
    def test_the_receipt_offers_a_gift_for_the_note_just_submitted(self):
        self.client.post(reverse("commemorations:submit"), note_payload())
        note = Commemoration.objects.get()
        response = self.client.get(reverse("commemorations:accepted", args=[note.pk]))
        self.assertContains(response, "data-offering")
        self.assertContains(response, "Пожертвование за записку")
        offering = response.context["offering"]
        self.assertEqual(offering["config"]["noteId"], note.pk)
        # записка не сорокоуст — цены сорокоуста ей не предлагаются
        self.assertNotIn(Purpose.SOROCOUST, {c["purpose"] for c in offering["chips"]})

    def test_a_sorokoust_receipt_offers_the_sorokoust_price(self):
        self.client.post(reverse("commemorations:submit"),
                         note_payload(kind=Commemoration.Kind.SOROKOUST))
        note = Commemoration.objects.get()
        chips = self.client.get(
            reverse("commemorations:accepted", args=[note.pk])).context["offering"]["chips"]
        self.assertEqual({c["purpose"] for c in chips}, {Purpose.SOROCOUST})

    def test_after_payment_the_script_lands_on_the_receipt(self):
        self.client.post(reverse("commemorations:submit"), note_payload())
        note = Commemoration.objects.get()
        response = self.client.get(reverse("commemorations:accepted_latest"))
        self.assertRedirects(response, reverse("commemorations:accepted", args=[note.pk]))

    def test_without_a_note_in_the_session_back_to_the_form(self):
        response = self.client.get(reverse("commemorations:accepted_latest"))
        self.assertRedirects(response, reverse("commemorations:submit"))


class PriceListTranslationTests(TestCase):
    def test_the_title_has_an_english_twin(self):
        offering = Offering.objects.create(
            title_ru="Просфора", title_en="Prosphora", purpose=Purpose.PROSPHORA, amount=4)
        from django.utils import translation

        with translation.override("en"):
            self.assertEqual(offering.title, "Prosphora")
        with translation.override("ru"):
            self.assertEqual(offering.title, "Просфора")
