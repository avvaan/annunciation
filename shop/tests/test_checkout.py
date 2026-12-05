"""Paying for an order: /shop/checkout/pay/ with Square mocked, the
card-testing guard, the letters and the confirmation page. Adapted from
St Nina's CheckoutPayTests, CheckoutPaySquareDisabledTests and
OrderConfirmationTests."""
import json
from decimal import Decimal
from unittest.mock import patch

import requests
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from payments.models import KIND_SHOP, PaymentAttempt
from shop.models import Order, ShopSettings

from .utils import BUYER_IP, SQUARE, make_product

CHARGE_OK = (True, "", "payment-123")


@override_settings(**SQUARE, OFFICE_EMAIL="office@example.com", PAYMENT_ATTEMPTS_PER_HOUR=3)
class CheckoutPayTests(TestCase):
    def setUp(self):
        self.product = make_product(name_ru="Толковая Библия", name_en="Explanatory Bible",
                                    price=Decimal("40.00"), stock=3)
        self.client.post(reverse("shop:cart_add", args=[self.product.pk]), {"quantity": 2})

    def pay(self, client=None, ip=BUYER_IP, **overrides):
        payload = {
            "source_id": "cnon:card-nonce-ok",
            "customer_name": "Покупатель Тестовый",
            "email": "buyer@example.com",
            "phone": "555-0100",
            "fulfillment_method": Order.FULFILLMENT_PICKUP,
            "delivery_address": "",
            "notes": "",
        }
        payload.update(overrides)
        return (client or self.client).post(reverse("shop:checkout_pay"), data=json.dumps(payload),
                                            content_type="application/json", REMOTE_ADDR=ip)

    def enable_delivery(self, fee="12.00"):
        config = ShopSettings.get_solo()
        config.delivery_enabled = True
        config.delivery_fee = Decimal(fee)
        config.save()

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_successful_pickup_order(self, charge):
        response = self.pay()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), {"success": True,
                                           "redirect_url": reverse("shop:order_confirmation")})
        order = Order.objects.get()
        self.assertEqual(order.status, Order.STATUS_PAID)
        self.assertEqual(order.fulfillment_method, Order.FULFILLMENT_PICKUP)
        self.assertEqual(order.subtotal, Decimal("80.00"))
        self.assertEqual(order.delivery_fee, Decimal("0"))
        self.assertEqual(order.total, Decimal("80.00"))
        self.assertEqual(order.square_payment_id, "payment-123")
        item = order.items.get()
        self.assertEqual((item.product_name, item.quantity, item.unit_price),
                         ("Толковая Библия", 2, Decimal("40.00")))
        # the amount comes from the cart, in cents; the note names the order
        self.assertEqual(charge.call_args.args[1], 8000)
        self.assertIn(order.order_number, charge.call_args.kwargs["note"])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 1)
        self.assertContains(self.client.get(reverse("shop:cart")), "Корзина пуста.")

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_the_office_and_the_buyer_get_letters(self, charge):
        self.pay(notes="Заберу в воскресенье")
        order = Order.objects.get()
        office, buyer = mail.outbox
        self.assertEqual(office.to, ["office@example.com"])
        self.assertIn(order.order_number, office.subject)
        self.assertIn("2 × Толковая Библия — $80.00", office.body)
        self.assertIn("Заберу в воскресенье", office.body)
        self.assertEqual(buyer.to, ["buyer@example.com"])
        self.assertIn("Спасибо за заказ", buyer.body)
        self.assertIn("Итого: $80.00", buyer.body)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_an_english_order_answers_in_english_and_tells_the_office_in_russian(self, charge):
        self.addCleanup(translation.activate, "ru")
        response = self.client.post("/en/shop/checkout/pay/", data=json.dumps({
            "source_id": "cnon:ok", "customer_name": "Buyer", "email": "buyer@example.com",
            "fulfillment_method": "pickup"}), content_type="application/json", REMOTE_ADDR=BUYER_IP)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["redirect_url"], "/en/shop/order/confirmation/")
        office, buyer = mail.outbox
        self.assertIn("Новый заказ в лавке", office.subject)
        # the record keeps the Russian name; the buyer reads their own language
        self.assertEqual(Order.objects.get().items.get().product_name, "Толковая Библия")
        self.assertIn("Толковая Библия", office.body)
        self.assertIn("2 × Explanatory Bible", buyer.body)
        page = self.client.get("/en/shop/order/confirmation/")
        self.assertContains(page, "2 × Explanatory Bible")

    @patch("payments.square.charge_once", return_value=(True, "", "payment-456"))
    def test_delivery_adds_the_fee_from_the_settings(self, charge):
        self.enable_delivery("12.00")
        response = self.pay(fulfillment_method=Order.FULFILLMENT_DELIVERY,
                            delivery_address="1 Example Street")
        self.assertEqual(response.status_code, 200, response.content)
        order = Order.objects.get()
        self.assertEqual(order.delivery_fee, Decimal("12.00"))
        self.assertEqual(order.total, Decimal("92.00"))
        self.assertEqual(order.delivery_address, "1 Example Street")
        self.assertEqual(charge.call_args.args[1], 9200)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_delivery_is_refused_unless_switched_on(self, charge):
        response = self.pay(fulfillment_method=Order.FULFILLMENT_DELIVERY,
                            delivery_address="1 Example Street")
        self.assertEqual(response.status_code, 400)
        charge.assert_not_called()

    def test_delivery_requires_address(self):
        self.enable_delivery()
        response = self.pay(fulfillment_method=Order.FULFILLMENT_DELIVERY, delivery_address="")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_invalid_email_rejected(self):
        self.assertEqual(self.pay(email="not-an-email").status_code, 400)
        self.assertFalse(Order.objects.exists())

    def test_missing_name_rejected(self):
        self.assertEqual(self.pay(customer_name="").status_code, 400)

    def test_missing_token_rejected(self):
        self.assertEqual(self.pay(source_id="").status_code, 400)

    def test_bad_json_and_get_are_refused(self):
        bad = self.client.post(reverse("shop:checkout_pay"), data="{", content_type="application/json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get(reverse("shop:checkout_pay")).status_code, 405)

    def test_an_empty_cart_is_refused(self):
        self.assertEqual(self.pay(client=Client()).status_code, 400)

    def test_declined_card_does_not_create_order(self):
        with patch("payments.square.charge_once", return_value=(False, "Карта отклонена.", "")):
            response = self.pay()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Карта отклонена.")
        self.assertFalse(Order.objects.exists())
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        attempt = PaymentAttempt.objects.get()
        self.assertEqual(attempt.kind, KIND_SHOP)
        self.assertFalse(attempt.succeeded)

    def test_square_unreachable_is_a_502_and_counts_as_an_attempt(self):
        with patch("payments.square.charge_once", side_effect=requests.ConnectionError("down")):
            response = self.pay()
        self.assertEqual(response.status_code, 502)
        self.assertFalse(Order.objects.exists())
        self.assertEqual(PaymentAttempt.objects.count(), 1)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_insufficient_stock_rejected_before_charging(self, charge):
        self.client.post(reverse("shop:cart_update", args=[self.product.pk]), {"quantity": 3})
        self.product.stock = 1
        self.product.save(update_fields=["stock"])
        response = self.pay()
        self.assertEqual(response.status_code, 400)
        self.assertIn("только 1 шт.", response.json()["error"])
        charge.assert_not_called()
        self.assertFalse(PaymentAttempt.objects.exists())

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_stock_clamped_at_zero_not_negative(self, charge):
        self.product.stock = 2
        self.product.save(update_fields=["stock"])
        self.assertEqual(self.pay().status_code, 200)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 0)

    @patch("payments.square.charge_once", return_value=(False, "Карта отклонена.", ""))
    def test_the_card_testing_guard_covers_the_store(self, charge):
        """The same allowance as the donation form, counted per address."""
        for _ in range(3):
            self.assertEqual(self.pay().status_code, 400)
        response = self.pay()
        self.assertEqual(response.status_code, 429)
        self.assertIs(response.json()["success"], False)
        self.assertEqual(charge.call_count, 3)
        # another address is not held up
        self.assertEqual(self.pay(ip="198.51.100.77").status_code, 400)

    @patch("payments.square.charge_once", return_value=CHARGE_OK)
    def test_behind_the_tunnel_the_visitor_address_is_counted(self, charge):
        response = self.client.post(
            reverse("shop:checkout_pay"),
            data=json.dumps({"source_id": "cnon:ok", "customer_name": "Покупатель",
                             "email": "buyer@example.com", "fulfillment_method": "pickup"}),
            content_type="application/json",
            REMOTE_ADDR="172.18.0.5", HTTP_CF_CONNECTING_IP="198.51.100.20")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(PaymentAttempt.objects.get().client_key, "198.51.100.20")

    def test_the_endpoint_requires_the_csrf_token(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("shop:checkout_pay"), data="{}", content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_a_closed_store_takes_no_payment(self):
        config = ShopSettings.get_solo()
        config.is_open = False
        config.save()
        self.assertEqual(self.pay().status_code, 503)


class CheckoutPaySquareDisabledTests(TestCase):
    def test_returns_503_when_square_not_configured(self):
        product = make_product(stock=2)
        self.client.post(reverse("shop:cart_add", args=[product.pk]), {"quantity": 1})
        with patch("payments.square.charge_once") as charge:
            response = self.client.post(
                reverse("shop:checkout_pay"),
                data=json.dumps({"source_id": "x", "customer_name": "Покупатель",
                                 "email": "buyer@example.com", "fulfillment_method": "pickup"}),
                content_type="application/json", REMOTE_ADDR=BUYER_IP)
        self.assertEqual(response.status_code, 503)
        charge.assert_not_called()


class OrderConfirmationTests(TestCase):
    def test_redirects_to_index_without_session_order(self):
        self.assertRedirects(self.client.get(reverse("shop:order_confirmation")),
                             reverse("shop:index"))

    def test_shows_order_from_session(self):
        order = Order.objects.create(customer_name="Покупатель", email="buyer@example.com",
                                     subtotal=Decimal("10.00"), total=Decimal("10.00"),
                                     status=Order.STATUS_PAID)
        order.items.create(product_name="Свеча", unit_price=Decimal("5.00"), quantity=2)
        session = self.client.session
        session["last_order_number"] = order.order_number
        session.save()
        response = self.client.get(reverse("shop:order_confirmation"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, order.order_number)
        self.assertContains(response, "buyer@example.com")
        self.assertContains(response, "2 × Свеча")
        self.assertContains(response, '<meta name="robots" content="noindex">')
        self.assertIn("no-cache", response["Cache-Control"])

    def test_another_order_number_is_not_shown(self):
        Order.objects.create(customer_name="Чужой", email="other@example.com")
        response = self.client.get(reverse("shop:order_confirmation"))
        self.assertRedirects(response, reverse("shop:index"))
