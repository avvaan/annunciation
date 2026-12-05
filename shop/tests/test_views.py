"""The public store pages: catalogue, product, cart, checkout page, the
closed store, and the English side. Adapted from St Nina's ViewTests and
SidebarTests."""
from decimal import Decimal

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import translation

from payments.tests.test_donations import po_translation
from shop.models import Category, ProductImage, ShopSettings

from .utils import SQUARE, TempMediaMixin, make_product, make_real_image


class CatalogueTests(TempMediaMixin, TestCase):
    def setUp(self):
        self.category = Category.objects.create(name="Иконы")
        self.product = make_product(name="Икона Казанской", category=self.category, stock=4)

    def test_index_lists_active_products(self):
        make_product(name="Скрытый товар", is_active=False)
        response = self.client.get(reverse("shop:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Икона Казанской")
        self.assertNotContains(response, "Скрытый товар")
        self.assertContains(response, "/static/css/shop.css")
        self.assertContains(response, 'href="/shop/%D0%B8')     # the product's own page

    def test_index_filters_by_category(self):
        books = Category.objects.create(name="Книги")
        make_product(name="Псалтирь", category=books, stock=2)
        response = self.client.get(reverse("shop:index"), {"category": self.category.slug})
        self.assertContains(response, "Икона Казанской")
        self.assertNotContains(response, "Псалтирь")
        self.assertEqual(response.context["active_category"], self.category)

    def test_an_unknown_category_is_a_404(self):
        self.assertEqual(self.client.get(reverse("shop:index"), {"category": "nope"}).status_code, 404)

    def test_sidebar_counts_only_active_products(self):
        make_product(name="Икона 2", category=self.category, stock=2)
        make_product(name="Скрытая", category=self.category, is_active=False)
        Category.objects.create(name="Пустой раздел")
        response = self.client.get(reverse("shop:index"))
        categories = {c.name: c for c in response.context["categories"]}
        self.assertEqual(categories["Иконы"].product_count, 2)
        self.assertNotIn("Пустой раздел", categories)
        self.assertEqual(response.context["total_product_count"], 2)

    def test_out_of_stock_is_marked_and_a_photo_is_shown(self):
        sold_out = make_product(name="Раскупленная книга", stock=0)
        ProductImage.objects.create(product=sold_out, image=make_real_image(), alt_text="Обложка")
        response = self.client.get(reverse("shop:index"))
        self.assertContains(response, "Нет в наличии")
        self.assertContains(response, 'alt="Обложка"')

    def test_empty_store(self):
        self.product.delete()
        self.assertContains(self.client.get(reverse("shop:index")), "Товары скоро появятся.")

    def test_product_detail(self):
        ProductImage.objects.create(product=self.product, image=make_real_image("a.jpg"), order=0)
        ProductImage.objects.create(product=self.product, image=make_real_image("b.jpg"), order=1)
        response = self.client.get(self.product.get_absolute_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1>Икона Казанской</h1>", html=True)
        self.assertContains(response, 'class="shop-thumb"', count=2)
        self.assertContains(response, reverse("shop:cart_add", args=[self.product.pk]))
        self.assertContains(response, 'max="4"')

    def test_product_detail_uses_seo_overrides(self):
        product = make_product(name="Чётки", seo_title="Чётки на 100 узелков",
                               seo_description="Шерстяные чётки ручной работы.",
                               seo_keywords="чётки, вервица")
        response = self.client.get(product.get_absolute_url())
        self.assertContains(response, "<title>Чётки на 100 узелков")
        self.assertContains(response, '<meta name="description" content="Шерстяные чётки ручной работы.">')
        self.assertContains(response, '<meta name="keywords" content="чётки, вервица">')

    def test_hidden_products_have_no_page(self):
        hidden = make_product(name="Скрытый", is_active=False)
        self.assertEqual(self.client.get(hidden.get_absolute_url()).status_code, 404)

    def test_the_store_paths_win_over_a_product_slug(self):
        self.assertEqual(self.client.get("/shop/cart/").resolver_match.url_name, "cart")
        self.assertEqual(self.client.get("/shop/checkout/").resolver_match.url_name, "checkout")

    def test_english_pages_live_under_en(self):
        # The request leaves English active in this thread; later tests
        # must start in Russian again.
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        self.product.name_en = "Kazan icon"
        self.product.save()
        response = self.client.get("/en/shop/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kazan icon")
        self.assertContains(response, 'lang="en"')


class CartViewTests(TestCase):
    def setUp(self):
        self.product = make_product(name="Молитвослов", price=Decimal("15.00"), stock=4)

    def add(self, quantity=1, product=None, **extra):
        product = product or self.product
        return self.client.post(reverse("shop:cart_add", args=[product.pk]),
                                {"quantity": quantity, **extra})

    def test_cart_add_and_view(self):
        response = self.add(2)
        self.assertRedirects(response, reverse("shop:cart"), fetch_redirect_response=False)
        response = self.client.get(reverse("shop:cart"))
        self.assertContains(response, "Молитвослов")
        self.assertContains(response, "$30,00")          # 2 × $15 in the Russian format
        self.assertContains(response, "«Молитвослов» в корзине.")
        self.assertContains(response, '<meta name="robots" content="noindex">')

    def test_add_goes_back_to_the_page_it_came_from_but_never_offsite(self):
        page = self.product.get_absolute_url()
        self.assertRedirects(self.add(next=page), page)
        self.assertRedirects(self.add(next="https://evil.example/"), reverse("shop:cart"))

    def test_cart_add_out_of_stock_rejected(self):
        sold_out = make_product(name="Раскуплено", stock=0)
        self.add(product=sold_out)
        response = self.client.get(reverse("shop:cart"))
        self.assertContains(response, "сейчас нет в наличии")
        self.assertNotContains(response, 'href="%s"' % sold_out.get_absolute_url())

    def test_cart_update_and_remove(self):
        self.add(1)
        self.client.post(reverse("shop:cart_update", args=[self.product.pk]), {"quantity": 3})
        self.assertContains(self.client.get(reverse("shop:cart")), "$45,00")
        self.client.post(reverse("shop:cart_remove", args=[self.product.pk]))
        self.assertContains(self.client.get(reverse("shop:cart")), "Корзина пуста.")

    def test_quantities_are_bounded(self):
        self.add("lots")
        self.client.post(reverse("shop:cart_update", args=[self.product.pk]), {"quantity": "-4"})
        self.assertContains(self.client.get(reverse("shop:cart")), "Корзина пуста.")

    def test_cart_actions_are_post_only(self):
        self.assertEqual(self.client.get(reverse("shop:cart_add", args=[self.product.pk])).status_code, 405)

    def test_checkout_redirects_when_cart_empty(self):
        self.assertRedirects(self.client.get(reverse("shop:checkout")), reverse("shop:index"))

    def test_the_cart_count_is_shown_in_the_store(self):
        self.add(3)
        self.assertContains(self.client.get(reverse("shop:index")), "Корзина (3)")


class CheckoutPageTests(TestCase):
    def setUp(self):
        self.product = make_product(name="Молитвослов", price=Decimal("1250.00"), stock=4)
        self.client.post(reverse("shop:cart_add", args=[self.product.pk]), {"quantity": 1})

    @override_settings(**SQUARE)
    def test_the_card_form_with_numbers_safe_for_the_script(self):
        response = self.client.get(reverse("shop:checkout"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="co-card"')
        self.assertContains(response, "https://sandbox.web.squarecdn.com/v1/square.js")
        self.assertContains(response, "var SUBTOTAL = 1250.00;")
        self.assertContains(response, "var DELIVERY_FEE = 0;")
        self.assertContains(response, "var PAY_URL = '/shop/checkout/pay/';")
        self.assertContains(response, "X-CSRFToken")
        self.assertContains(response, 'id="co-apple-pay"')
        self.assertNotContains(response, 'value="delivery"')
        self.assertIn("csrftoken", response.cookies)

    @override_settings(**SQUARE)
    def test_delivery_is_offered_only_when_switched_on(self):
        config = ShopSettings.get_solo()
        config.delivery_enabled = True
        config.delivery_fee = Decimal("12.00")
        config.pickup_details = "В свечной лавке после литургии."
        config.save()
        response = self.client.get(reverse("shop:checkout"))
        self.assertContains(response, 'value="delivery"')
        self.assertContains(response, "var DELIVERY_FEE = 12.00;")
        self.assertContains(response, "В свечной лавке после литургии.")

    def test_without_square_the_page_says_so(self):
        response = self.client.get(reverse("shop:checkout"))
        self.assertContains(response, "Оплата онлайн пока не настроена.")
        self.assertNotContains(response, "square.js")


class ClosedStoreTests(TestCase):
    def setUp(self):
        self.product = make_product()
        config = ShopSettings.get_solo()
        config.is_open = False
        config.save()

    def test_the_index_says_closed_and_lists_nothing(self):
        response = self.client.get(reverse("shop:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Лавка на сайте сейчас закрыта.")
        self.assertNotContains(response, self.product.name)

    def test_the_other_pages_lead_back_to_the_index(self):
        for url in (self.product.get_absolute_url(), reverse("shop:cart"), reverse("shop:checkout")):
            self.assertRedirects(self.client.get(url), reverse("shop:index"))
        response = self.client.post(reverse("shop:cart_add", args=[self.product.pk]))
        self.assertRedirects(response, reverse("shop:index"))


class EnglishCatalogueTests(TestCase):
    """django.mo is compiled after the merge, so the strings are checked at
    their source, the .po."""

    def test_the_store_strings_have_english(self):
        for msgid, english in (
            ("Церковная лавка", "Church store"),
            ("Корзина пуста.", "Your cart is empty."),
            ("Оформить заказ", "Check out"),
            ("Самовывоз из храма", "Pick up at the church"),
        ):
            self.assertEqual(po_translation(msgid), english, msgid)
