"""Models, the cart, photo handling and the seed command.
Adapted from St Nina's shop/tests.py (ModelTests, ProductImageTests,
SEOFieldTests, ProductImageRotateTests, CartTests, SeedCategoriesCommandTests)."""
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import translation
from PIL import Image

from shop.cart import Cart
from shop.images import MAX_SIDE, ImageRejected, prepare_upload
from shop.management.commands.seed_shop_categories import CATEGORIES
from shop.models import Category, Order, OrderItem, Product, ProductImage, ShopSettings, unique_slug

from .utils import TempMediaMixin, make_product, make_real_image


class ModelTests(TestCase):
    def test_product_slug_auto_generated(self):
        product = make_product(name="Lestvitsa Divine Ascent")
        self.assertEqual(product.slug, "lestvitsa-divine-ascent")

    def test_cyrillic_name_keeps_a_readable_slug(self):
        product = make_product(name="Молитвослов крупным шрифтом")
        self.assertEqual(product.slug, "молитвослов-крупным-шрифтом")
        self.assertEqual(product.get_absolute_url(), "/shop/%D0%BC%D0%BE%D0%BB%D0%B8%D1%82%D0%B2%D0%BE%D1%81%D0%BB%D0%BE%D0%B2-%D0%BA%D1%80%D1%83%D0%BF%D0%BD%D1%8B%D0%BC-%D1%88%D1%80%D0%B8%D1%84%D1%82%D0%BE%D0%BC/")

    def test_duplicate_names_get_distinct_slugs(self):
        first = make_product(name="Свеча")
        second = make_product(name="Свеча")
        self.assertEqual(first.slug, "свеча")
        self.assertEqual(second.slug, "свеча-2")

    def test_reserved_paths_are_never_slugs(self):
        for word in ("cart", "checkout", "order"):
            self.assertEqual(make_product(name=word).slug, f"{word}-2")

    def test_category_slug_auto_generated(self):
        category = Category.objects.create(name="Prayer Books")
        self.assertEqual(category.slug, "prayer-books")

    def test_in_stock_property(self):
        self.assertTrue(make_product(stock=1).in_stock)
        self.assertFalse(make_product(name="Нет", stock=0).in_stock)

    def test_order_item_line_total(self):
        product = make_product(price=Decimal("9.50"))
        order = Order.objects.create(customer_name="Покупатель", email="buyer@example.com")
        item = OrderItem.objects.create(order=order, product=product, product_name=product.name,
                                        unit_price=product.price, quantity=3)
        self.assertEqual(item.line_total, Decimal("28.50"))

    def test_order_number_is_generated_and_unique(self):
        a = Order.objects.create(customer_name="A", email="a@example.com")
        b = Order.objects.create(customer_name="B", email="b@example.com")
        self.assertEqual(len(a.order_number), 10)
        self.assertNotEqual(a.order_number, b.order_number)

    def test_cost_price_defaults_to_zero(self):
        product = make_product(price=Decimal("20.00"))
        self.assertEqual(product.cost_price, Decimal("0"))
        self.assertEqual(product.profit, Decimal("20.00"))

    def test_profit_is_price_minus_cost(self):
        product = make_product(price=Decimal("20.00"), cost_price=Decimal("7.50"))
        self.assertEqual(product.profit, Decimal("12.50"))

    def test_profit_can_be_negative(self):
        product = make_product(price=Decimal("10.00"), cost_price=Decimal("15.00"))
        self.assertEqual(product.profit, Decimal("-5.00"))

    def test_margin_percent(self):
        product = make_product(price=Decimal("20.00"), cost_price=Decimal("5.00"))
        self.assertEqual(product.margin_percent, Decimal("75.00"))

    def test_margin_percent_none_when_price_is_zero(self):
        product = make_product(price=Decimal("0"), cost_price=Decimal("5.00"))
        self.assertIsNone(product.margin_percent)

    def test_shop_settings_is_a_singleton_with_safe_defaults(self):
        config = ShopSettings.get_solo()
        self.assertTrue(config.is_open)
        self.assertFalse(config.delivery_enabled)
        self.assertEqual(config.delivery_fee, Decimal("0"))
        self.assertEqual(ShopSettings.get_solo().pk, config.pk)

    def test_translated_name_falls_back_to_russian(self):
        product = make_product(name_ru="Чётки", name_en="")
        with translation.override("en"):
            self.assertEqual(Product.objects.get(pk=product.pk).name, "Чётки")
        product.name_en = "Prayer rope"
        product.save()
        with translation.override("en"):
            self.assertEqual(Product.objects.get(pk=product.pk).name, "Prayer rope")

    def test_unique_slug_helper(self):
        make_product(name="A", slug="taken")
        self.assertEqual(unique_slug(Product, "taken"), "taken-2")
        self.assertEqual(unique_slug(Product, ""), "item")


class SEOFieldTests(TestCase):
    def test_effective_seo_title_falls_back_to_name(self):
        self.assertEqual(make_product(name="Икона Казанской").effective_seo_title, "Икона Казанской")

    def test_effective_seo_title_uses_override(self):
        product = make_product(name="Икона", seo_title="Писаная икона на доске")
        self.assertEqual(product.effective_seo_title, "Писаная икона на доске")

    def test_effective_seo_description_falls_back_to_description(self):
        product = make_product(description="Икона на липовой доске для домашнего иконостаса.")
        self.assertIn("липовой доске", product.effective_seo_description)

    def test_effective_seo_description_is_trimmed_and_tag_free(self):
        product = make_product(description="<p>" + "слово " * 60 + "</p>")
        self.assertNotIn("<p>", product.effective_seo_description)
        self.assertLessEqual(len(product.effective_seo_description), 160)

    def test_effective_seo_description_uses_override(self):
        product = make_product(description="Длинное описание.", seo_description="Коротко для поисковиков.")
        self.assertEqual(product.effective_seo_description, "Коротко для поисковиков.")


class ProductImageTests(TempMediaMixin, TestCase):
    def test_no_images_returns_none_and_empty_urls(self):
        product = make_product()
        self.assertIsNone(product.primary_image)
        self.assertEqual(product.image_thumb_url, "")
        self.assertEqual(product.image_full_url, "")

    def test_primary_image_is_lowest_order(self):
        product = make_product()
        second = ProductImage.objects.create(product=product, image=make_real_image("b.jpg"), order=2)
        first = ProductImage.objects.create(product=product, image=make_real_image("a.jpg"), order=1)
        self.assertEqual(product.primary_image, first)
        self.assertNotEqual(product.primary_image, second)

    def test_image_thumb_and_full_url_use_primary_image(self):
        product = make_product()
        ProductImage.objects.create(product=product, image=make_real_image(), order=0)
        self.assertTrue(product.image_thumb_url.startswith("/media/shop/products/"))
        self.assertTrue(product.image_full_url)

    def test_deleting_one_image_keeps_others(self):
        product = make_product()
        keep = ProductImage.objects.create(product=product, image=make_real_image("a.jpg"), order=0)
        gone = ProductImage.objects.create(product=product, image=make_real_image("b.jpg"), order=1)
        gone.delete()
        self.assertEqual(list(product.images.all()), [keep])

    def test_rotate_swaps_width_and_height(self):
        image = ProductImage.objects.create(product=make_product(),
                                            image=make_real_image(width=120, height=60))
        image.rotate(clockwise=True)
        image.refresh_from_db()
        with Image.open(image.image) as after:
            self.assertEqual(after.size, (60, 120))

    def test_rotate_replaces_the_stored_file(self):
        image = ProductImage.objects.create(product=make_product(), image=make_real_image())
        old_name = image.image.name
        storage = image.image.storage
        image.rotate(clockwise=False)
        self.assertNotEqual(image.image.name, old_name)
        self.assertFalse(storage.exists(old_name))


class PrepareUploadTests(TestCase):
    def test_large_photo_is_shrunk(self):
        result = prepare_upload(make_real_image("big.jpg", width=MAX_SIDE * 2, height=MAX_SIDE))
        with Image.open(result) as im:
            self.assertEqual(im.size, (MAX_SIDE, MAX_SIDE // 2))
            self.assertEqual(im.format, "JPEG")
        self.assertEqual(result.name, "big.jpg")

    def test_png_stays_png(self):
        result = prepare_upload(make_real_image("logo.png", fmt="PNG"))
        self.assertEqual(result.name, "logo.png")

    def test_not_an_image_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        with self.assertRaises(ImageRejected):
            prepare_upload(SimpleUploadedFile("x.jpg", b"not an image", content_type="image/jpeg"))


class _Request:
    def __init__(self, session):
        self.session = session


class CartTests(TestCase):
    def cart(self):
        return Cart(_Request(self.client.session))

    def test_add_and_iterate(self):
        product = make_product(stock=10)
        cart = self.cart()
        cart.add(product, 2)
        items = list(cart)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["quantity"], 2)
        self.assertEqual(items[0]["line_total"], product.price * 2)
        self.assertEqual(len(cart), 2)

    def test_add_clamps_to_stock(self):
        product = make_product(stock=3)
        cart = self.cart()
        cart.add(product, 10)
        self.assertEqual(list(cart)[0]["quantity"], 3)

    def test_set_quantity_zero_removes(self):
        product = make_product(stock=5)
        cart = self.cart()
        cart.add(product, 2)
        cart.set_quantity(product, 0)
        self.assertEqual(list(cart), [])

    def test_subtotal(self):
        cart = self.cart()
        cart.add(make_product(name="Книга 1", price=Decimal("10.00")), 2)
        cart.add(make_product(name="Книга 2", price=Decimal("4.50")), 1)
        self.assertEqual(cart.subtotal, Decimal("24.50"))

    def test_hidden_or_deleted_products_drop_out(self):
        hidden = make_product(name="Скрытый")
        gone = make_product(name="Удалённый")
        cart = self.cart()
        cart.add(hidden, 1)
        cart.add(gone, 1)
        hidden.is_active = False
        hidden.save()
        gone.delete()
        self.assertEqual(list(self.cart()), [])

    def test_tampered_session_is_ignored(self):
        session = self.client.session
        session["shop_cart"] = {"1": "lots", "abc": {"quantity": "9"}}
        cart = Cart(_Request(session))
        self.assertEqual(list(cart), [])
        self.assertEqual(cart.subtotal, Decimal("0"))

    def test_request_without_session_gets_an_empty_cart(self):
        cart = Cart(object())
        self.assertEqual(len(cart), 0)


class SeedCategoriesCommandTests(TestCase):
    def test_creates_all_standard_categories_in_both_languages(self):
        call_command("seed_shop_categories", stdout=StringIO())
        self.assertEqual(Category.objects.count(), len(CATEGORIES))
        for name_ru, name_en in CATEGORIES:
            category = Category.objects.get(name_ru=name_ru)
            self.assertEqual(category.name_en, name_en)

    def test_idempotent_on_rerun(self):
        call_command("seed_shop_categories", stdout=StringIO())
        call_command("seed_shop_categories", stdout=StringIO())
        self.assertEqual(Category.objects.count(), len(CATEGORIES))
