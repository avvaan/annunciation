"""The store's admin: the product page's photo gallery and AI endpoints,
profit, orders and settings. Adapted from St Nina's ProductGalleryAdminViewTests,
ProductGalleryRotateAdminViewTests, ProductAIAdminViewTests,
ProductAdminUniqueSlugTests and AdminTests."""
import json
from decimal import Decimal
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from shop.admin import OrderAdmin, ProductAdmin
from shop.ai_content import ProductAIError
from shop.models import Order, Product, ProductImage, ShopSettings

from .utils import PLAIN_STATIC, TempMediaMixin, make_product, make_real_image


def superuser(username="admin"):
    return get_user_model().objects.create_superuser(username, f"{username}@example.com", "pw")


class GalleryAdminViewTests(TempMediaMixin, TestCase):
    """The product page manages photos with a drag-and-drop gallery instead
    of an inline formset — these hit its JSON endpoints directly."""

    def setUp(self):
        self.client.force_login(superuser())
        self.product = make_product()

    def upload(self, *files):
        return self.client.post(reverse("admin:shop_product_gallery_upload", args=[self.product.pk]),
                                {"images": list(files)})

    def test_upload_creates_images_in_order(self):
        response = self.upload(make_real_image("a.jpg"), make_real_image("b.jpg"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "created": 2, "errors": []})
        self.assertEqual(list(self.product.images.values_list("order", flat=True)), [1, 2])

    def test_upload_appends_after_existing_images(self):
        ProductImage.objects.create(product=self.product, image=make_real_image("first.jpg"), order=4)
        self.assertTrue(self.upload(make_real_image("second.jpg")).json()["ok"])
        self.assertEqual(list(self.product.images.values_list("order", flat=True)), [4, 5])

    def test_upload_shrinks_a_big_photo(self):
        self.upload(make_real_image("big.jpg", width=4000, height=2000))
        with Image.open(self.product.images.get().image) as im:
            self.assertEqual(max(im.size), 1600)

    def test_a_file_that_is_not_an_image_is_refused_with_its_name(self):
        response = self.upload(SimpleUploadedFile("notes.jpg", b"not an image", "image/jpeg"),
                               make_real_image("good.jpg"))
        data = response.json()
        self.assertEqual(data["created"], 1)
        self.assertIn("notes.jpg", data["errors"][0])
        bad_only = self.upload(SimpleUploadedFile("x.jpg", b"nope", "image/jpeg"))
        self.assertEqual(bad_only.status_code, 400)
        self.assertFalse(bad_only.json()["ok"])

    def test_upload_requires_at_least_one_file(self):
        response = self.client.post(
            reverse("admin:shop_product_gallery_upload", args=[self.product.pk]), {})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_the_endpoints_take_post_only(self):
        response = self.client.get(
            reverse("admin:shop_product_gallery_upload", args=[self.product.pk]))
        self.assertEqual(response.status_code, 405)

    def test_delete_removes_image_and_file(self):
        image = ProductImage.objects.create(product=self.product, image=make_real_image())
        storage, name = image.image.storage, image.image.name
        response = self.client.post(
            reverse("admin:shop_product_gallery_delete_image", args=[image.pk]))
        self.assertEqual(response.json(), {"ok": True})
        self.assertFalse(ProductImage.objects.filter(pk=image.pk).exists())
        self.assertFalse(storage.exists(name))

    def test_reorder_updates_order_field(self):
        first = ProductImage.objects.create(product=self.product, image=make_real_image("a.jpg"), order=0)
        second = ProductImage.objects.create(product=self.product, image=make_real_image("b.jpg"), order=1)
        response = self.client.post(
            reverse("admin:shop_product_gallery_reorder", args=[self.product.pk]),
            data=json.dumps({"order": [second.pk, first.pk]}), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Product.objects.get(pk=self.product.pk).primary_image, second)

    def test_reorder_never_touches_another_products_photos(self):
        other = ProductImage.objects.create(product=make_product(name="Другой"),
                                            image=make_real_image(), order=7)
        self.client.post(reverse("admin:shop_product_gallery_reorder", args=[self.product.pk]),
                         data=json.dumps({"order": [other.pk]}), content_type="application/json")
        other.refresh_from_db()
        self.assertEqual(other.order, 7)

    def test_reorder_rejects_a_bad_body(self):
        url = reverse("admin:shop_product_gallery_reorder", args=[self.product.pk])
        self.assertEqual(self.client.post(url, data="{", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(url, data='{"order": 5}',
                                          content_type="application/json").status_code, 400)

    def test_rotate_view_rotates_and_returns_new_src(self):
        image = ProductImage.objects.create(product=self.product,
                                            image=make_real_image(width=100, height=50))
        response = self.client.post(
            reverse("admin:shop_product_gallery_rotate_image", args=[image.pk]),
            data=json.dumps({"direction": "right"}), content_type="application/json")
        data = response.json()
        self.assertTrue(data["ok"])
        image.refresh_from_db()
        self.assertEqual(data["src"], image.thumb_url)
        with Image.open(image.image) as im:
            self.assertEqual(im.size, (50, 100))

    def test_gallery_endpoints_require_staff_login(self):
        image = ProductImage.objects.create(product=self.product, image=make_real_image())
        anonymous = Client()
        for url in (reverse("admin:shop_product_gallery_upload", args=[self.product.pk]),
                    reverse("admin:shop_product_gallery_rotate_image", args=[image.pk]),
                    reverse("admin:shop_product_gallery_delete_image", args=[image.pk])):
            self.assertNotEqual(anonymous.post(url).status_code, 200, url)
        self.assertTrue(ProductImage.objects.filter(pk=image.pk).exists())

    def test_staff_who_may_only_view_products_cannot_change_photos(self):
        viewer = get_user_model().objects.create_user("viewer", "v@example.com", "pw", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_product"))
        client = Client()
        client.force_login(viewer)
        response = client.post(reverse("admin:shop_product_gallery_upload", args=[self.product.pk]),
                               {"images": [make_real_image()]})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.product.images.exists())

    def test_product_admin_has_no_image_inline(self):
        self.assertEqual(list(ProductAdmin.inlines), [])


@override_settings(STORAGES=PLAIN_STATIC)
class AdminPagesTests(TempMediaMixin, TestCase):
    def setUp(self):
        self.client.force_login(superuser())

    def test_change_page_renders_gallery_and_ai_off_without_a_key(self):
        product = make_product()
        ProductImage.objects.create(product=product, image=make_real_image())
        with self.settings(SHOP_ANTHROPIC_API_KEY=""):
            response = self.client.get(reverse("admin:shop_product_change", args=[product.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="shop-gallery"')
        self.assertContains(response, "Главное")
        self.assertContains(response, "shop/admin_product.js")
        self.assertContains(response, 'data-ai=""')
        # both languages of the translated fields are on the form
        self.assertContains(response, 'name="name_ru"')
        self.assertContains(response, 'name="name_en"')

    def test_change_page_offers_ai_with_a_key(self):
        product = make_product()
        with self.settings(SHOP_ANTHROPIC_API_KEY="k"):
            response = self.client.get(reverse("admin:shop_product_change", args=[product.pk]))
        self.assertContains(response, 'data-ai="1"')
        self.assertContains(response, reverse("admin:shop_product_ai_seo", args=[product.pk]))

    def test_add_page_and_changelists_render(self):
        order = Order.objects.create(customer_name="Покупатель", email="buyer@example.com",
                                     status=Order.STATUS_PAID)
        for url in (reverse("admin:shop_product_add"),
                    reverse("admin:shop_product_changelist"),
                    reverse("admin:shop_category_changelist"),
                    reverse("admin:shop_order_changelist"),
                    reverse("admin:shop_order_change", args=[order.pk])):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_settings_open_as_one_screen(self):
        response = self.client.get(reverse("admin:shop_shopsettings_changelist"))
        self.assertRedirects(response, reverse("admin:shop_shopsettings_change",
                                               args=[ShopSettings.get_solo().pk]))


class ProductAIAdminViewTests(TestCase):
    def setUp(self):
        self.client.force_login(superuser())
        self.product = make_product()

    def post(self, name, data=None):
        return self.client.post(reverse(f"admin:shop_product_ai_{name}", args=[self.product.pk]),
                                data or {})

    @patch("shop.admin.generate_description", return_value="Новое описание.")
    def test_ai_description_view_returns_generated_text(self, generate):
        response = self.post("description", {"current_description": "старое", "language": "en"})
        self.assertEqual(response.json(), {"ok": True, "description": "Новое описание."})
        self.assertEqual(generate.call_args.args[1:], ("старое", "en"))

    @patch("shop.admin.generate_description", side_effect=ProductAIError("ИИ недоступен."))
    def test_ai_description_view_surfaces_error(self, generate):
        response = self.post("description")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "ИИ недоступен."})

    @patch("shop.admin.generate_seo", return_value={
        "seo_title": "Заголовок", "seo_description": "Описание.", "seo_keywords": "а, б"})
    def test_ai_seo_view_returns_fields(self, generate):
        data = self.post("seo").json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["seo_keywords"], "а, б")
        self.assertEqual(generate.call_args.args[1], "ru")

    @patch("shop.admin.generate_title", return_value="Лучшее название")
    def test_ai_title_view_returns_generated_title(self, generate):
        data = self.post("title", {"current_title": "старое"}).json()
        self.assertEqual(data, {"ok": True, "title": "Лучшее название"})

    @patch("shop.admin.generate_title", side_effect=ProductAIError("нет"))
    def test_ai_title_view_surfaces_error(self, generate):
        self.assertEqual(self.post("title").status_code, 400)

    @patch("shop.admin.generate_slug", return_value="better-slug")
    def test_ai_slug_view_returns_generated_slug(self, generate):
        self.assertEqual(self.post("slug").json()["slug"], "better-slug")

    @patch("shop.admin.generate_slug", return_value="taken-slug")
    def test_ai_slug_view_dedupes_against_other_products(self, generate):
        make_product(name="Другой", slug="taken-slug")
        self.assertEqual(self.post("slug").json()["slug"], "taken-slug-2")

    @patch("shop.admin.generate_slug", return_value="same-slug")
    def test_ai_slug_view_allows_products_own_current_slug(self, generate):
        self.product.slug = "same-slug"
        self.product.save(update_fields=["slug"])
        self.assertEqual(self.post("slug").json()["slug"], "same-slug")

    def test_ai_endpoints_require_staff_login(self):
        with patch("shop.admin.generate_description") as generate:
            response = Client().post(reverse("admin:shop_product_ai_description",
                                             args=[self.product.pk]))
        self.assertNotEqual(response.status_code, 200)
        generate.assert_not_called()


class ProductAdminUniqueSlugTests(TestCase):
    def test_unique_slug_returns_base_when_free(self):
        self.assertEqual(ProductAdmin._unique_slug("new-slug"), "new-slug")

    def test_unique_slug_increments_on_collision(self):
        make_product(name="A", slug="taken")
        self.assertEqual(ProductAdmin._unique_slug("taken"), "taken-2")
        make_product(name="B", slug="taken-2")
        self.assertEqual(ProductAdmin._unique_slug("taken"), "taken-3")

    def test_unique_slug_excludes_given_pk(self):
        product = make_product(name="A", slug="mine")
        self.assertEqual(ProductAdmin._unique_slug("mine", exclude_pk=product.pk), "mine")

    def test_a_store_path_is_never_suggested(self):
        self.assertEqual(ProductAdmin._unique_slug("checkout"), "checkout-2")


class OrderAndProductAdminTests(TestCase):
    def test_order_admin_has_no_add_permission(self):
        self.assertFalse(OrderAdmin(Order, AdminSite()).has_add_permission(request=None))

    def test_mark_fulfilled_action(self):
        order = Order.objects.create(customer_name="Покупатель", email="buyer@example.com",
                                     status=Order.STATUS_PAID)
        OrderAdmin(Order, AdminSite()).mark_fulfilled(None, Order.objects.filter(pk=order.pk))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_FULFILLED)

    def test_profit_display_shows_amount_and_margin(self):
        product = make_product(price=Decimal("20.00"), cost_price=Decimal("5.00"))
        html = ProductAdmin(Product, AdminSite()).profit_display(product)
        self.assertIn("$15.00", html)
        self.assertIn("75%", html)
        self.assertIn("#1f7a33", html)

    def test_profit_display_uses_red_for_a_loss(self):
        product = make_product(price=Decimal("10.00"), cost_price=Decimal("15.00"))
        self.assertIn("#a12121", ProductAdmin(Product, AdminSite()).profit_display(product))

    def test_cost_price_is_editable_in_the_changelist(self):
        self.assertIn("cost_price", ProductAdmin.list_editable)

    def test_settings_cannot_be_deleted_or_duplicated(self):
        from shop.admin import ShopSettingsAdmin

        model_admin = ShopSettingsAdmin(ShopSettings, AdminSite())
        ShopSettings.get_solo()
        self.assertFalse(model_admin.has_add_permission(None))
        self.assertFalse(model_admin.has_delete_permission(None))
