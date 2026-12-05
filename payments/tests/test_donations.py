"""/donate/pay/ — purposes and the commemorations offerings, the
card-testing guard, recurring gifts, the cancel link, Apple Pay, and the
pages. Ported from St Nina's
main/tests.py (SquarePaymentPurposeTests, DonationCardTestingGuardTests,
SquareRecurringDonationTests, DonationCancelTests,
ApplePayDomainAssociationTests), adapted to this site. Square is always
mocked."""
import json
import re
import tempfile
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.core import mail, signing
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from commemorations import offerings
from commemorations.models import Commemoration, NoteOffering, Offering
from payments import cancel, purposes, square
from payments.models import (
    PURPOSE_COMMEMORATION,
    PURPOSE_GENERAL,
    PURPOSE_PROSPHORA,
    PURPOSE_SOROCOUST,
    DonationRecord,
    PaymentAttempt,
    PaymentSettings,
)

SQUARE = dict(SQUARE_APPLICATION_ID="app-id", SQUARE_ACCESS_TOKEN="token",
              SQUARE_LOCATION_ID="location", SQUARE_ENVIRONMENT="sandbox")
TUNNEL = "172.18.0.5"
CHARGE_OK = (True, "", "payment-id")


class _Resp:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


PO_FILE = Path(__file__).resolve().parents[2] / "locale" / "en" / "LC_MESSAGES" / "django.po"


def _po_string(lines):
    return "".join(json.loads(line) for line in lines)


def po_translation(msgid):
    """The English msgstr for ``msgid`` in the .po (the source of the .mo)."""
    entries, current, field = {}, {"msgid": [], "msgstr": []}, None
    for raw in PO_FILE.read_text(encoding="utf-8").splitlines() + [""]:
        line = raw.strip()
        if line.startswith("msgid "):
            if current["msgid"] or current["msgstr"]:
                entries[_po_string(current["msgid"])] = _po_string(current["msgstr"])
            current, field = {"msgid": [line[6:]], "msgstr": []}, "msgid"
        elif line.startswith("msgstr "):
            current["msgstr"], field = [line[7:]], "msgstr"
        elif line.startswith('"') and field:
            current[field].append(line)
        elif not line:
            field = None
    if current["msgid"]:
        entries[_po_string(current["msgid"])] = _po_string(current["msgstr"])
    return entries.get(msgid)


NOTE_FIELDS = {"requester_name": "Анна", "requester_email": "anna@example.com",
               "living_names": "Марии"}


def price_list():
    """The commemorations area's price list, as the office would fill it in."""
    rows = {
        "suggested": Offering.objects.create(title="За записку",
                                             purpose=Offering.Purpose.COMMEMORATION, amount=15),
        "prosphora": Offering.objects.create(title="Просфора",
                                             purpose=Offering.Purpose.PROSPHORA, amount=3),
        "sorokoust": Offering.objects.create(title="Сорокоуст",
                                             purpose=Offering.Purpose.SOROCOUST, amount=40,
                                             max_names=4),
    }
    return rows


class PayMixin:
    IP = "203.0.113.7"

    def pay(self, amount=5, ip=IP, path="/donate/pay/", meta=None, **fields):
        """POST straight to gunicorn from ``ip`` (a public peer); ``meta`` adds
        or overrides headers."""
        payload = {"source_id": "cnon:card-nonce-ok", "amount": amount,
                   "frequency": "one-time"}
        payload.update(fields)
        extra = {"REMOTE_ADDR": ip} if ip is not None else {}
        extra.update(meta or {})
        return self.client.post(path, data=json.dumps(payload),
                                content_type="application/json", **extra)

    def via_tunnel(self, visitor, amount=5, **meta):
        """POST as the home server delivers it: from the cloudflared container,
        with Cloudflare's CF-Connecting-IP."""
        return self.pay(amount=amount, ip=TUNNEL,
                        meta={"HTTP_CF_CONNECTING_IP": visitor, **meta})

    def attempts(self, key=IP):
        return PaymentAttempt.objects.filter(client_key=key)


@override_settings(**SQUARE, DONATION_MIN_AMOUNT=5, OFFICE_EMAIL="office@example.com")
class SquarePaymentPurposeTests(PayMixin, TestCase):
    """The offerings with a commemoration note go through this view on the
    commemorations area's contract (commemorations/offerings.py): its
    check_offering before Square, its record_offering after."""

    def setUp(self):
        for name, row in price_list().items():
            setattr(self, name, row)

    def offering(self, amount, purpose, **fields):
        return self.pay(amount=amount, purpose=purpose, **{**NOTE_FIELDS, **fields})

    def test_sorocoust_requires_its_price(self):
        with patch("payments.square.charge_once", return_value=CHARGE_OK) as charge:
            response = self.offering(20, PURPOSE_SOROCOUST, sorocoust_living_names="Марии")
        self.assertEqual(response.status_code, 400)
        self.assertIn("$40", response.json()["error"])
        charge.assert_not_called()
        self.assertFalse(PaymentAttempt.objects.exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_a_commemoration_offering_goes_through_end_to_end(self, charge):
        """What the notes page posts, as it posts it: the note is saved with
        its offering, the payment is logged and linked, the office is told."""
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                reverse("payments:square_payment"),
                data=json.dumps({
                    "source_id": "cnon:card-nonce-ok", "amount": "15", "frequency": "one-time",
                    "purpose": PURPOSE_COMMEMORATION, "kind": "liturgy",
                    "offering_id": str(self.suggested.pk),
                    "requester_name": "Анна", "requester_email": "anna@example.com",
                    "requester_phone": "", "living_names": "Марии\nИоанна",
                    "departed_names": "Елены", "notes": "",
                    "commemoration_submission_id": "",
                }),
                content_type="application/json", REMOTE_ADDR=self.IP,
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"success": True})
        charge.assert_called_once()
        self.assertEqual(charge.call_args.args[1], 1500)
        note = Commemoration.objects.get()
        self.assertEqual(note.kind, Commemoration.Kind.LITURGY)
        self.assertEqual(note.living_list, ["Марии", "Иоанна"])
        offering = NoteOffering.objects.get()
        self.assertEqual(offering.note, note)
        self.assertEqual(offering.amount, Decimal("15.00"))
        self.assertEqual(offering.payment_id, "payment-id")
        record = DonationRecord.objects.get()
        self.assertEqual(record.purpose, PURPOSE_COMMEMORATION)
        self.assertEqual(record.linked_object, note)
        self.assertTrue(PaymentAttempt.objects.get().succeeded)
        self.assertEqual(self.client.session["last_commemoration"], note.pk)
        office = [m for m in mail.outbox if m.to == ["office@example.com"]]
        self.assertEqual(len(office), 1)
        self.assertIn("с пожертвованием онлайн", office[0].subject)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_records_sorocoust_payment_and_its_commemoration(self, charge):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.offering(
                40, PURPOSE_SOROCOUST, requester_name="Чтец",
                sorocoust_living_names="Марии\nИоанна", sorocoust_departed_names="Елены",
            )
        self.assertEqual(response.status_code, 200, response.content)
        record = DonationRecord.objects.get()
        note = Commemoration.objects.get()
        self.assertEqual(record.purpose, PURPOSE_SOROCOUST)
        self.assertEqual(record.linked_object, note)
        self.assertEqual(note.kind, Commemoration.Kind.SOROKOUST)
        self.assertEqual(note.total_liturgies, 40)
        self.assertEqual(note.requester_name, "Чтец")
        self.assertEqual(note.living_names, "Марии\nИоанна")
        self.assertIsNotNone(note.first_service_date)
        self.assertEqual(note.offerings.get().title, "Сорокоуст")
        self.assertEqual(record.square_payment_id, "payment-id")
        self.assertIn("Сорокоуст", charge.call_args.kwargs["note"])
        self.assertEqual(mail.outbox[-1].to, ["office@example.com"])

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_sorocoust_limits_names_per_list_from_the_price_list(self, charge):
        response = self.offering(40, PURPOSE_SOROCOUST, sorocoust_living_names="А\nБ\nВ\nГ\nД")
        self.assertEqual(response.status_code, 400)
        charge.assert_not_called()
        self.sorokoust.max_names = 6
        self.sorokoust.save()
        response = self.offering(40, PURPOSE_SOROCOUST, sorocoust_living_names="А\nБ\nВ\nГ\nД")
        self.assertEqual(response.status_code, 200, response.content)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_prosphora_below_the_minimum_is_taken_at_its_price(self, charge):
        response = self.offering(3, PURPOSE_PROSPHORA, living_names="Марии")
        self.assertEqual(response.status_code, 200, response.content)
        record = DonationRecord.objects.get()
        note = Commemoration.objects.get()
        self.assertEqual(record.purpose, PURPOSE_PROSPHORA)
        self.assertEqual(record.amount, 3)
        self.assertEqual(record.linked_object, note)
        self.assertEqual(note.kind, Commemoration.Kind.LITURGY)
        self.assertEqual(note.offerings.get().title, "Просфора")
        self.assertEqual(charge.call_args.args[1], 300)
        self.assertIn("Просфора", charge.call_args.kwargs["note"])

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_fixed_prices_are_held_exactly(self, charge):
        self.assertEqual(self.offering(5, PURPOSE_PROSPHORA, living_names="Марии").status_code, 400)
        self.assertEqual(self.offering(50, PURPOSE_SOROCOUST,
                                       sorocoust_living_names="Марии").status_code, 400)
        charge.assert_not_called()

    def test_prosphora_requires_names_when_no_saved_note(self):
        response = self.pay(amount=3, purpose=PURPOSE_PROSPHORA,
                            requester_email="anna@example.com")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DonationRecord.objects.exists())

    def test_a_contact_is_required_as_on_the_notes_form(self):
        response = self.pay(amount=10, purpose=PURPOSE_COMMEMORATION, living_names="Марии")
        self.assertEqual(response.status_code, 400)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_note_this_session_submitted_is_linked_not_duplicated(self, charge):
        note = Commemoration.objects.create(living_names="Марии")
        session = self.client.session
        session["last_commemoration"] = note.pk
        session.save()
        response = self.pay(amount=10, purpose=PURPOSE_COMMEMORATION,
                            commemoration_submission_id=str(note.pk))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(Commemoration.objects.count(), 1)
        self.assertEqual(note.offerings.count(), 1)
        self.assertEqual(DonationRecord.objects.get().linked_object, note)

    def test_somebody_elses_note_id_is_ignored(self):
        other = Commemoration.objects.create(living_names="Чужие имена")
        # no names and a note id this session did not submit: names required
        response = self.pay(amount=10, purpose=PURPOSE_COMMEMORATION,
                            requester_email="anna@example.com",
                            commemoration_submission_id=other.pk)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DonationRecord.objects.exists())
        self.assertFalse(other.offerings.exists())

    def test_an_unpriced_offering_is_not_available(self):
        Offering.objects.filter(purpose__in=[PURPOSE_PROSPHORA, PURPOSE_SOROCOUST]).delete()
        for purpose, names in ((PURPOSE_PROSPHORA, {"living_names": "Марии"}),
                               (PURPOSE_SOROCOUST, {"sorocoust_living_names": "Марии"})):
            response = self.offering(40, purpose, **names)
            self.assertEqual(response.status_code, 400, purpose)
            self.assertIn("пока не принимается", response.json()["error"])

    def test_offerings_are_one_time_only(self):
        response = self.offering(10, PURPOSE_COMMEMORATION, frequency="monthly",
                                 email="a@example.com")
        self.assertEqual(response.status_code, 400)
        self.assertIn("только разовые", response.json()["error"])

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_an_unknown_purpose_is_a_general_gift(self, charge):
        self.assertEqual(self.pay(amount=10, purpose="nonsense").status_code, 200)
        self.assertEqual(DonationRecord.objects.get().purpose, PURPOSE_GENERAL)
        self.assertFalse(Commemoration.objects.exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_a_failing_record_does_not_turn_a_paid_gift_into_an_error(self, charge):
        with patch("commemorations.offerings.record_offering",
                   side_effect=RuntimeError("database hiccup")), \
                self.assertLogs("payments.views", level="ERROR"):
            response = self.offering(10, PURPOSE_COMMEMORATION)
        self.assertEqual(response.json(), {"success": True})
        self.assertIsNone(DonationRecord.objects.get().linked_object)

    @patch("payments.square.charge_once", return_value=(False, "Карта отклонена.", ""))
    def test_a_declined_card_saves_no_note(self, charge):
        response = self.offering(10, PURPOSE_COMMEMORATION)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Commemoration.objects.exists())
        self.assertFalse(DonationRecord.objects.exists())

    def test_the_purposes_match_the_commemorations_contract(self):
        self.assertEqual(set(purposes.OFFERING_PURPOSES), set(offerings.OFFERING_PURPOSES))
        self.assertEqual(set(purposes.FIXED_PRICE_PURPOSES), set(offerings.FIXED_PRICE_PURPOSES))

    def test_the_notes_page_finds_this_view(self):
        self.assertEqual(reverse("payments:square_payment"), "/donate/pay/")
        self.assertEqual(offerings.pay_url(), "/donate/pay/")

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_csrf_token_is_accepted_in_the_header(self, charge):
        client = Client(enforce_csrf_checks=True)
        client.get(reverse("payments:donate_online"))
        token = client.cookies["csrftoken"].value
        response = client.post(
            "/donate/pay/", data=json.dumps({"source_id": "x", "amount": 5}),
            content_type="application/json", HTTP_X_CSRFTOKEN=token, REMOTE_ADDR=self.IP,
        )
        self.assertEqual(response.status_code, 200, response.content)


@override_settings(**SQUARE, DONATION_MIN_AMOUNT=5, PAYMENT_ATTEMPTS_PER_HOUR=3)
class DonationCardTestingGuardTests(PayMixin, TestCase):
    """The two guards on /donate/pay/ after St Nina's $1 card-testing run: a
    $5 minimum where the donor picks the amount, and three card attempts per
    address per rolling hour, accepted or declined."""

    def setUp(self):
        price_list()

    # ── the minimum ──

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_general_gift_of_4_99_is_refused_and_square_is_not_called(self, charge):
        response = self.pay(amount=4.99)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {
            "success": False, "error": "Пожалуйста, укажите сумму не менее $5.",
        })
        charge.assert_not_called()
        self.assertFalse(self.attempts().exists())
        self.assertFalse(DonationRecord.objects.exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_general_gift_of_5_is_accepted(self, charge):
        response = self.pay(amount=5)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"success": True})
        self.assertEqual(charge.call_args.args[1], 500)
        self.assertEqual(DonationRecord.objects.get().amount, 5)
        attempt = self.attempts().get()
        self.assertTrue(attempt.succeeded)
        self.assertEqual(attempt.amount, 5)
        self.assertEqual(attempt.kind, "one-time")
        self.assertEqual(attempt.purpose, PURPOSE_GENERAL)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_amounts_are_rounded_to_cents(self, charge):
        self.assertEqual(self.pay(amount="10.005").status_code, 200)
        self.assertEqual(charge.call_args.args[1], 1001)

    @override_settings(SQUARE_PLAN_VARIATION_MONTHLY="plan-m")
    @patch("payments.square.subscribe", return_value=(True, "", "sub-1", "cust-1"))
    def test_recurring_gift_below_the_minimum_is_refused(self, subscribe):
        response = self.pay(amount=4, frequency="monthly", email="donor@example.com")
        self.assertEqual(response.status_code, 400)
        self.assertIn("$5", response.json()["error"])
        subscribe.assert_not_called()
        self.assertFalse(self.attempts().exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_commemoration_offering_is_a_chosen_amount_and_needs_the_minimum(self, charge):
        response = self.pay(amount=2, purpose=PURPOSE_COMMEMORATION, living_names="Марии")
        self.assertEqual(response.status_code, 400)
        self.assertIn("$5", response.json()["error"])
        charge.assert_not_called()

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_prosphora_below_the_minimum_is_still_accepted_at_its_price(self, charge):
        response = self.pay(amount=3, purpose=PURPOSE_PROSPHORA, **NOTE_FIELDS)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(charge.call_args.args[1], 300)
        self.assertEqual(self.attempts().get().purpose, PURPOSE_PROSPHORA)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_fixed_prices_are_held_exactly(self, charge):
        self.assertEqual(self.pay(amount=5, purpose=PURPOSE_PROSPHORA,
                                  **NOTE_FIELDS).status_code, 400)
        self.assertEqual(self.pay(amount=50, purpose=PURPOSE_SOROCOUST,
                                  sorocoust_living_names="Марии",
                                  requester_email="anna@example.com").status_code, 400)
        charge.assert_not_called()

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_not_a_number_is_refused_rather_than_crashing(self, charge):
        for amount in ("NaN", "Infinity", "-5", "five", None, True, [], {}):
            response = self.pay(amount=amount)
            self.assertEqual(response.status_code, 400, amount)
        charge.assert_not_called()

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_absurd_amounts_and_bodies_are_refused(self, charge):
        self.assertEqual(self.pay(amount=10_000_000).status_code, 400)
        for body in ("not json", "[1, 2]", '"text"'):
            response = self.client.post("/donate/pay/", data=body,
                                        content_type="application/json", REMOTE_ADDR=self.IP)
            self.assertEqual(response.status_code, 400, body)
        charge.assert_not_called()

    @override_settings(DONATION_MIN_AMOUNT=10)
    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_minimum_is_a_setting(self, charge):
        response = self.pay(amount=9)
        self.assertEqual(response.status_code, 400)
        self.assertIn("$10", response.json()["error"])
        self.assertEqual(self.pay(amount=10).status_code, 200)

    # ── the attempt limit ──

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_three_attempts_pass_and_the_fourth_is_429_without_calling_square(self, charge):
        for _ in range(3):
            self.assertEqual(self.pay(amount=5).status_code, 200)
        response = self.pay(amount=5)
        self.assertEqual(response.status_code, 429)
        body = response.json()
        self.assertEqual(set(body), {"success", "error"})
        self.assertIs(body["success"], False)
        self.assertIn("через час", body["error"])
        self.assertIn("в храме", body["error"])
        self.assertEqual(charge.call_count, 3)
        self.assertEqual(self.attempts().count(), 3)    # the refusal is not stored
        self.assertEqual(DonationRecord.objects.count(), 3)

    @patch("payments.square.charge_once", return_value=(False, "Card declined.", ""))
    def test_a_declined_attempt_counts_too(self, charge):
        for _ in range(3):
            response = self.pay(amount=5)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["error"], "Card declined.")
        self.assertEqual(self.pay(amount=5).status_code, 429)
        self.assertEqual(charge.call_count, 3)
        rows = list(self.attempts())
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(not a.succeeded and a.error == "Card declined." for a in rows))
        self.assertFalse(DonationRecord.objects.exists())

    @patch("payments.square.charge_once", side_effect=requests.ConnectionError("down"))
    def test_an_attempt_square_could_not_answer_counts_too(self, charge):
        for _ in range(3):
            self.assertEqual(self.pay(amount=5).status_code, 502)
        self.assertEqual(self.pay(amount=5).status_code, 429)
        self.assertEqual(charge.call_count, 3)
        self.assertIn("ConnectionError", self.attempts().first().error)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_a_different_address_is_not_affected(self, charge):
        for _ in range(3):
            self.pay(amount=5)
        self.assertEqual(self.pay(amount=5).status_code, 429)
        self.assertEqual(self.pay(amount=5, ip="198.51.100.20").status_code, 200)
        self.assertEqual(charge.call_count, 4)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_attempts_older_than_an_hour_no_longer_count(self, charge):
        now = timezone.now()
        for _ in range(3):
            PaymentAttempt.objects.create(client_key=self.IP, amount=1,
                                          created_at=now - timedelta(minutes=61))
        self.assertEqual(self.pay(amount=5).status_code, 200)
        # …but three inside the hour do.
        self.attempts().delete()
        for _ in range(3):
            PaymentAttempt.objects.create(client_key=self.IP, amount=1,
                                          created_at=now - timedelta(minutes=59))
        self.assertEqual(self.pay(amount=5).status_code, 429)
        self.assertEqual(charge.call_count, 1)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_requests_refused_by_validation_do_not_use_up_attempts(self, charge):
        for _ in range(5):
            self.assertEqual(self.pay(amount=1).status_code, 400)
        self.assertEqual(self.pay(amount=5, source_id="").status_code, 400)
        self.assertEqual(self.pay(amount=3, purpose=PURPOSE_PROSPHORA).status_code, 400)
        self.assertEqual(self.pay(amount=5).status_code, 200)
        self.assertEqual(self.attempts().count(), 1)

    @override_settings(SQUARE_PLAN_VARIATION_MONTHLY="plan-m")
    @patch("payments.cancel.send_cancel_link", return_value=True)
    @patch("payments.square.subscribe", return_value=(True, "", "sub-1", "cust-1"))
    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_recurring_setups_and_one_time_gifts_share_the_allowance(self, charge, subscribe, _m):
        self.assertEqual(self.pay(amount=5).status_code, 200)
        for _ in range(2):
            response = self.pay(amount=25, frequency="monthly", email="donor@example.com")
            self.assertEqual(response.status_code, 200)
        response = self.pay(amount=25, frequency="monthly", email="donor@example.com")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(subscribe.call_count, 2)
        recurring = self.attempts().filter(kind="recurring")
        self.assertEqual(recurring.count(), 2)
        self.assertEqual(recurring.first().frequency, "monthly")

    # ── whose address the limit counts ──

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_a_forged_x_forwarded_for_does_not_buy_a_fresh_allowance(self, charge):
        # Straight to gunicorn…
        for n in range(3):
            self.assertEqual(self.pay(meta={"HTTP_X_FORWARDED_FOR": f"10.9.8.{n}"}).status_code, 200)
        self.assertEqual(self.pay(meta={"HTTP_X_FORWARDED_FOR": "10.9.8.99"}).status_code, 429)
        # …and through the tunnel, where Cloudflare appends to whatever the
        # sender wrote.
        for n in range(3):
            response = self.via_tunnel("198.51.100.44",
                                       HTTP_X_FORWARDED_FOR=f"10.7.7.{n}, 198.51.100.44")
            self.assertEqual(response.status_code, 200)
        response = self.via_tunnel("198.51.100.44", HTTP_X_FORWARDED_FOR="10.7.7.99")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(charge.call_count, 6)
        self.assertEqual(self.attempts(self.IP).count(), 3)
        self.assertEqual(self.attempts("198.51.100.44").count(), 3)
        self.assertFalse(PaymentAttempt.objects.filter(client_key__startswith="10.").exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_requests_through_the_tunnel_are_counted_by_cf_connecting_ip(self, charge):
        for _ in range(3):
            self.assertEqual(self.via_tunnel("198.51.100.50").status_code, 200)
        self.assertEqual(self.via_tunnel("198.51.100.50").status_code, 429)
        # Another visitor through the very same tunnel container.
        self.assertEqual(self.via_tunnel("198.51.100.51").status_code, 200)
        row = self.attempts("198.51.100.50").first()
        self.assertEqual(row.ip, "198.51.100.50")
        self.assertFalse(self.attempts(TUNNEL).exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_a_forged_cf_connecting_ip_straight_to_gunicorn_is_counted_by_its_peer(self, charge):
        peer = "198.51.100.9"                 # a public address, not the tunnel
        for n in range(3):
            response = self.pay(ip=peer, meta={"HTTP_CF_CONNECTING_IP": f"192.0.2.{n}"})
            self.assertEqual(response.status_code, 200)
        response = self.pay(ip=peer, meta={"HTTP_CF_CONNECTING_IP": "192.0.2.99"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(set(self.attempts(peer).values_list("ip", flat=True)), {peer})
        self.assertFalse(PaymentAttempt.objects.filter(client_key__startswith="192.0.2.").exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_ipv6_addresses_in_one_64_share_an_allowance(self, charge):
        for visitor in ("2001:db8:abcd:12::1", "2001:db8:abcd:12:ffff::2",
                        "2001:db8:abcd:12:1234:5678:9abc:def0"):
            self.assertEqual(self.via_tunnel(visitor).status_code, 200)
        self.assertEqual(self.via_tunnel("2001:db8:abcd:12::99").status_code, 429)
        # The next /64 is somebody else.
        self.assertEqual(self.via_tunnel("2001:db8:abcd:13::1").status_code, 200)
        rows = self.attempts("2001:db8:abcd:12::/64")
        self.assertEqual(rows.count(), 3)
        self.assertIn("2001:db8:abcd:12:ffff::2", set(rows.values_list("ip", flat=True)))

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_everyone_who_cannot_be_told_apart_shares_one_closed_bucket(self, charge):
        unknowns = [
            {"REMOTE_ADDR": TUNNEL},                                   # tunnel, no visitor
            {"REMOTE_ADDR": TUNNEL, "HTTP_CF_CONNECTING_IP": "junk"},
            {"REMOTE_ADDR": ""},
            {"REMOTE_ADDR": TUNNEL, "HTTP_CF_CONNECTING_IP": "<script>"},
        ]
        for meta in unknowns[:3]:
            self.assertEqual(self.pay(ip=None, meta=meta).status_code, 200, meta)
        self.assertEqual(self.pay(ip=None, meta=unknowns[3]).status_code, 429)
        self.assertEqual(self.attempts("unknown").count(), 3)

    @override_settings(PAYMENT_ATTEMPTS_PER_HOUR=1)
    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_limit_is_a_setting(self, charge):
        self.assertEqual(self.pay(amount=5).status_code, 200)
        self.assertEqual(self.pay(amount=5).status_code, 429)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_english_endpoint_holds_the_same_lines(self, charge):
        for _ in range(3):
            self.assertEqual(self.pay(amount=5, path="/en/donate/pay/").status_code, 200)
        self.assertEqual(self.pay(amount=5, path="/en/donate/pay/").status_code, 429)
        low = self.pay(amount=2, ip="198.51.100.30", path="/en/donate/pay/")
        self.assertEqual(low.status_code, 400)

    def test_the_refusals_have_english_translations(self):
        # django.mo is compiled once after the merge, so the catalogue is
        # checked at its source.
        self.assertIn("payment attempts", po_translation(
            "С этой сети сделано слишком много попыток оплаты. Пожалуйста, попробуйте "
            "снова примерно через час или пожертвуйте лично в храме."))
        self.assertEqual(po_translation("Пожалуйста, укажите сумму не менее $%(min)s."),
                         "Please enter an amount of at least $%(min)s.")

    def test_the_endpoint_still_requires_the_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(
            "/donate/pay/", data=json.dumps({"source_id": "x", "amount": 5}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_only_post(self):
        self.assertEqual(self.client.get("/donate/pay/").status_code, 405)

    @override_settings(SQUARE_ACCESS_TOKEN="")
    def test_without_square_the_endpoint_says_so(self):
        response = self.pay(amount=5)
        self.assertEqual(response.status_code, 503)
        self.assertIs(response.json()["success"], False)

    def test_the_attempt_log_is_read_only_in_the_admin(self):
        from django.contrib.admin.sites import site
        model_admin = site._registry[PaymentAttempt]
        request = RequestFactory().get("/admin/")
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))


class SquareRecurringDonationTests(TestCase):
    """The shape of the three calls a recurring gift makes to Square.

    Pinned because the mistake this guards against was silent in every test
    and loud only on St Nina's live page: a subscription's own ``phases[]``
    entry takes no ``pricing`` (that field belongs to the *catalog* plan
    phase), and Square answers a request carrying one with "The field named
    'phases[0].pricing' is unrecognized".
    """

    def _fake_post(self):
        calls = []

        def post(url, **kwargs):
            calls.append((url, kwargs.get("json") or {}))
            if url.endswith("/v2/customers"):
                return _Resp({"customer": {"id": "cust-1"}})
            if url.endswith("/v2/cards"):
                return _Resp({"card": {"id": "card-1"}})
            return _Resp({"subscription": {"id": "sub-1"}})

        return post, calls

    @override_settings(**SQUARE)
    def test_amount_is_sent_as_price_override_money_not_a_phase(self):
        post, calls = self._fake_post()
        with patch("payments.square.requests.post", side_effect=post):
            ok, error, subscription_id, customer_id = square.subscribe(
                "cnon:card-nonce-ok", 2500, "plan-variation-1", "donor@example.com")
        self.assertTrue(ok, error)
        self.assertEqual((subscription_id, customer_id), ("sub-1", "cust-1"))
        url, body = calls[-1]
        self.assertTrue(url.endswith("/v2/subscriptions"))
        self.assertTrue(url.startswith("https://connect.squareupsandbox.com"))
        self.assertEqual(body["price_override_money"], {"amount": 2500, "currency": "USD"})
        self.assertNotIn("phases", body)
        self.assertEqual(body["plan_variation_id"], "plan-variation-1")
        self.assertEqual(body["card_id"], "card-1")
        self.assertEqual(body["customer_id"], "cust-1")
        self.assertEqual(body["location_id"], "location")

    @override_settings(**SQUARE)
    def test_a_failed_subscription_reports_squares_own_message(self):
        def post(url, **kwargs):
            if url.endswith("/v2/customers"):
                return _Resp({"customer": {"id": "cust-1"}})
            if url.endswith("/v2/cards"):
                return _Resp({"card": {"id": "card-1"}})
            return _Resp({"errors": [{"detail": "The field named 'x' is unrecognized"}]}, 400)

        with patch("payments.square.requests.post", side_effect=post):
            ok, error, subscription_id, customer_id = square.subscribe(
                "cnon:card-nonce-ok", 2500, "plan-variation-1", "donor@example.com")
        self.assertFalse(ok)
        self.assertIn("unrecognized", error)
        self.assertEqual(subscription_id, "")
        self.assertEqual(customer_id, "cust-1")

    @override_settings(**{**SQUARE, "SQUARE_ENVIRONMENT": "production"})
    def test_the_catalog_plan_keeps_pricing_on_its_own_phases(self):
        """The other half of the pair: on the *catalog* object ``pricing`` is
        exactly right, so the fix above must not be carried over to here."""
        captured = {}

        def post(url, **kwargs):
            captured["url"] = url
            captured["body"] = kwargs.get("json") or {}
            return _Resp({"id_mappings": [
                {"client_object_id": "#weekly", "object_id": "w"},
                {"client_object_id": "#monthly", "object_id": "m"},
                {"client_object_id": "#annual", "object_id": "a"},
            ]})

        out = StringIO()
        with patch("payments.management.commands.setup_square_subscriptions.requests.post",
                   side_effect=post):
            call_command("setup_square_subscriptions", stdout=out)
        self.assertTrue(captured["url"].startswith("https://connect.squareup.com"))
        self.assertTrue(captured["url"].endswith("/v2/catalog/object"))
        variations = captured["body"]["object"]["subscription_plan_data"]["subscription_plan_variations"]
        self.assertEqual(len(variations), 3)
        for variation in variations:
            phase = variation["subscription_plan_variation_data"]["phases"][0]
            self.assertEqual(phase["pricing"]["type"], "STATIC")
            self.assertIn("cadence", phase)
        self.assertIn("SQUARE_PLAN_VARIATION_WEEKLY=w", out.getvalue())

    @override_settings(SQUARE_ACCESS_TOKEN="", SQUARE_LOCATION_ID="")
    def test_the_command_needs_the_keys(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("setup_square_subscriptions", stdout=StringIO())

    @override_settings(**SQUARE)
    def test_recurring_needs_an_email_and_an_available_plan(self):
        client_kwargs = {"content_type": "application/json", "REMOTE_ADDR": "203.0.113.8"}
        body = {"source_id": "cnon:ok", "amount": 30, "frequency": "monthly"}
        with override_settings(SQUARE_PLAN_VARIATION_MONTHLY=""):
            response = self.client.post("/donate/pay/", json.dumps(body), **client_kwargs)
            self.assertEqual(response.status_code, 400)
            self.assertIn("недоступен", response.json()["error"])
        with override_settings(SQUARE_PLAN_VARIATION_MONTHLY="plan-m"):
            response = self.client.post("/donate/pay/", json.dumps(body), **client_kwargs)
            self.assertEqual(response.status_code, 400)
            self.assertIn("e-mail", response.json()["error"])
        self.assertFalse(PaymentAttempt.objects.exists())


class DonationCancelTests(TestCase):
    """A recurring donor stops their own gift from the link in their e-mail."""

    def setUp(self):
        self.record = DonationRecord.objects.create(
            kind="recurring", amount=25, frequency="weekly", email="donor@example.com",
            square_subscription_id="sub-1", square_customer_id="cust-1",
        )
        self.url = reverse("payments:donation_cancel", args=[cancel.make_token(self.record)])

    def test_opening_the_link_only_asks(self):
        # Mail scanners open every link in a message; a GET must cancel nothing.
        with patch("payments.square.requests.post") as post:
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Да, остановить пожертвование")
        self.assertContains(response, "noindex")
        post.assert_not_called()
        self.record.refresh_from_db()
        self.assertIsNone(self.record.cancelled_at)

    @override_settings(SQUARE_ACCESS_TOKEN="token", OFFICE_EMAIL="office@example.com")
    def test_confirming_cancels_in_square_and_tells_the_office(self):
        resp = _Resp({"subscription": {"id": "sub-1", "canceled_date": "2026-10-01"}})
        with patch("payments.square.requests.post", return_value=resp) as post:
            response = self.client.post(self.url)
        self.assertTrue(post.call_args[0][0].endswith("/v2/subscriptions/sub-1/cancel"))
        self.assertContains(response, "Регулярное пожертвование остановлено")
        self.assertContains(response, "1 октября 2026")
        self.record.refresh_from_db()
        self.assertIsNotNone(self.record.cancelled_at)
        self.assertEqual(str(self.record.cancel_effective), "2026-10-01")
        self.assertEqual(mail.outbox[-1].to, ["office@example.com"])

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_the_office_address_falls_back_to_site_settings(self):
        from core.models import SiteSettings
        site = SiteSettings.get_solo()
        site.email = "parish@example.com"
        site.save()
        with patch("payments.square.requests.post", return_value=_Resp({"subscription": {}})):
            self.client.post(self.url)
        self.assertEqual(mail.outbox[-1].to, ["parish@example.com"])

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_a_second_confirm_does_not_call_square_again(self):
        resp = _Resp({"subscription": {"id": "sub-1"}})
        with patch("payments.square.requests.post", return_value=resp) as post:
            self.client.post(self.url)
            response = self.client.post(self.url)
        self.assertEqual(post.call_count, 1)
        self.assertContains(response, "уже остановлено")

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_one_already_cancelled_in_the_dashboard_counts_as_stopped(self):
        refused = _Resp({"errors": [{"detail": "already canceled"}]}, 400)
        looked = _Resp({"subscription": {"status": "CANCELED", "canceled_date": "2026-09-01"}})
        with patch("payments.square.requests.post", return_value=refused), \
                patch("payments.square.requests.get", return_value=looked):
            response = self.client.post(self.url)
        self.assertContains(response, "Регулярное пожертвование остановлено")
        self.record.refresh_from_db()
        self.assertIsNotNone(self.record.cancelled_at)

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_a_refusal_is_shown_and_nothing_is_recorded(self):
        refused = _Resp({"errors": [{"detail": "Square is unhappy"}]}, 400)
        looked = _Resp({"subscription": {"status": "ACTIVE"}})
        with patch("payments.square.requests.post", return_value=refused), \
                patch("payments.square.requests.get", return_value=looked):
            response = self.client.post(self.url)
        self.assertContains(response, "Square is unhappy")
        self.record.refresh_from_db()
        self.assertIsNone(self.record.cancelled_at)

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_square_unreachable_is_shown_and_nothing_is_recorded(self):
        with patch("payments.square.requests.post", side_effect=requests.Timeout()):
            response = self.client.post(self.url)
        self.assertContains(response, "Не удалось связаться")
        self.record.refresh_from_db()
        self.assertIsNone(self.record.cancelled_at)

    def test_a_tampered_or_foreign_token_is_refused(self):
        other = DonationRecord.objects.create(
            kind="recurring", amount=10, frequency="monthly", square_subscription_id="sub-2")
        # A token signed for one gift, with its pk swapped for another's.
        forged = signing.dumps({"r": other.pk, "s": "sub-1"}, salt=cancel.SALT)
        for token in (forged, "garbage", cancel.make_token(self.record) + "x"):
            with self.subTest(token=token[:12]):
                response = self.client.get(reverse("payments:donation_cancel", args=[token]))
                self.assertEqual(response.status_code, 404)
                self.assertContains(response, "Ссылка не работает", status_code=404)

    def test_the_page_opens_under_en(self):
        response = self.client.get("/en" + self.url)
        self.assertContains(response, '<html lang="en">')
        self.assertEqual(po_translation("Да, остановить пожертвование"), "Yes, stop my gift")

    @override_settings(**SQUARE, SITE_URL="https://parish.example")
    def test_a_new_recurring_gift_emails_the_donor_their_link(self):
        def post(url, **kwargs):
            if url.endswith("/v2/customers"):
                return _Resp({"customer": {"id": "cust-9"}})
            if url.endswith("/v2/cards"):
                return _Resp({"card": {"id": "card-9"}})
            return _Resp({"subscription": {"id": "sub-9"}})

        with override_settings(SQUARE_PLAN_VARIATION_MONTHLY="plan-m"), \
                patch("payments.square.requests.post", side_effect=post):
            response = self.client.post(
                reverse("payments:square_payment"),
                data=json.dumps({"source_id": "cnon:ok", "amount": 30,
                                 "frequency": "monthly", "email": "new@example.com"}),
                content_type="application/json", REMOTE_ADDR="203.0.113.9",
            )
        self.assertEqual(response.json(), {"success": True})
        record = DonationRecord.objects.get(square_subscription_id="sub-9")
        self.assertEqual(record.kind, "recurring")
        self.assertEqual(record.square_customer_id, "cust-9")
        message = mail.outbox[-1]
        self.assertEqual(message.to, ["new@example.com"])
        # The link is read from the letter, not signed again here: a second
        # signature would carry a different timestamp once a second ticks over.
        links = set(re.findall(r"https://parish\.example/donate/cancel/(\S+)/", message.body))
        self.assertEqual(len(links), 1, message.body)
        token = links.pop()
        self.assertEqual(cancel.record_for_token(token), record)
        link = "https://parish.example/donate/cancel/%s/" % token
        self.assertIn("Сохраните это письмо", message.body)
        self.assertIn("Please keep this e-mail", message.body)
        # …and the link in it actually opens the page for that gift.
        page = self.client.get(link.replace("https://parish.example", ""))
        self.assertContains(page, "каждый месяц")
        self.assertContains(page, "30,00")

    def test_the_admin_can_send_the_link_to_donors_who_never_had_one(self):
        from django.contrib.admin.sites import site
        admin_obj = site._registry[DonationRecord]
        request = RequestFactory().get("/admin/")
        request.user = get_user_model().objects.create_superuser("boss", "b@example.com", "x")
        DonationRecord.objects.create(kind="one-time", amount=5, email="once@example.com")
        with patch.object(admin_obj, "message_user"):
            admin_obj.email_cancel_link(request, DonationRecord.objects.all())
        self.assertEqual([m.to for m in mail.outbox], [["donor@example.com"]])

    @override_settings(SQUARE_ACCESS_TOKEN="token")
    def test_the_admin_can_stop_a_gift_in_square(self):
        from django.contrib.admin.sites import site
        admin_obj = site._registry[DonationRecord]
        request = RequestFactory().get("/admin/")
        with patch("payments.square.requests.post",
                   return_value=_Resp({"subscription": {}})), \
                patch.object(admin_obj, "message_user"):
            admin_obj.cancel_in_square(request, DonationRecord.objects.all())
        self.record.refresh_from_db()
        self.assertIsNotNone(self.record.cancelled_at)


class ApplePayDomainAssociationTests(TestCase):
    URL = "/.well-known/apple-developer-merchantid-domain-association"

    def test_is_404_until_the_file_from_square_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir, override_settings(
            APPLE_PAY_DOMAIN_ASSOCIATION_FILE=Path(tmpdir) / "missing",
        ):
            response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 404)

    def test_serves_the_file_verbatim_as_plain_text(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "apple-developer-merchantid-domain-association"
            path.write_bytes(b"7B227073704964223A2246")
            with override_settings(APPLE_PAY_DOMAIN_ASSOCIATION_FILE=path):
                response = self.client.get(self.URL)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertEqual(response.content, b"7B227073704964223A2246")

    def test_is_never_redirected_to_a_language_prefix_or_a_trailing_slash(self):
        with tempfile.TemporaryDirectory() as tmpdir, override_settings(
            APPLE_PAY_DOMAIN_ASSOCIATION_FILE=Path(tmpdir) / "missing",
        ):
            response = self.client.get(self.URL, HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("Location", response)
        self.assertEqual(reverse("apple_pay_domain_association"), self.URL)


@override_settings(**SQUARE, DONATION_MIN_AMOUNT=5)
class DonationPagesTests(TestCase):

    def test_the_online_page_asks_for_the_minimum_and_offers_nothing_below_it(self):
        config = PaymentSettings.get_solo()
        config.preset_amounts = "2, 10, 50, 1000"
        config.save()
        html = self.client.get("/donate/online/").content.decode()
        self.assertIn('min="5"', html)
        self.assertIn("var MIN_AMOUNT = 5;", html)
        self.assertIn("Пожалуйста, укажите сумму не менее $5.", html)
        chips = [a for a in re.findall(r'name="amount_choice" value="([\d.]+)"', html)]
        self.assertEqual(chips, ["10", "50", "1000"])
        self.assertIn("sandbox.web.squarecdn.com", html)
        self.assertIn("give-apple-pay", html)
        self.assertIn("/static/css/payments.css", html)

    def test_the_english_page_posts_to_the_english_endpoint(self):
        html = self.client.get("/en/donate/online/").content.decode()
        self.assertIn("var PAY_URL = '/en/donate/pay/';", html)
        self.assertIn("var LOCALE = 'en-US';", html)

    def test_recurring_options_appear_only_with_their_plans(self):
        html = self.client.get("/donate/online/").content.decode()
        self.assertNotIn('name="frequency"', html)
        with override_settings(SQUARE_PLAN_VARIATION_MONTHLY="plan-m"):
            html = self.client.get("/donate/online/").content.decode()
        self.assertIn('value="monthly"', html)
        self.assertNotIn('value="weekly"', html)

    @override_settings(SQUARE_APPLICATION_ID="")
    def test_without_square_the_online_page_leads_to_the_donation_page(self):
        self.assertRedirects(self.client.get("/donate/online/"), "/donation/")

    def test_the_donation_page_offers_the_card_form_only_with_square(self):
        html = self.client.get("/donation/").content.decode()
        self.assertIn(reverse("payments:donate_online"), html)
        self.assertIn(reverse("payments:pledge"), html)
        with override_settings(SQUARE_ACCESS_TOKEN=""):
            html = self.client.get("/donation/").content.decode()
        self.assertNotIn(reverse("payments:donate_online"), html)

    def test_page_context_helper_for_other_pages(self):
        with translation.override("ru"):
            context = square.page_context()
        self.assertTrue(context["square_enabled"])
        self.assertEqual(context["donation_min_amount"], 5)
        self.assertEqual(context["square_sdk_url"], "https://sandbox.web.squarecdn.com/v1/square.js")
