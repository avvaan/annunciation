import json

from django.contrib import admin, messages
from django.http import HttpResponseNotAllowed, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import path
from django.utils.html import format_html
from modeltranslation.admin import TranslationAdmin

from . import ai_content
from .ai_content import (
    ProductAIError,
    generate_description,
    generate_seo,
    generate_slug,
    generate_title,
)
from .images import ImageRejected, prepare_upload
from .models import Category, Order, OrderItem, Product, ProductImage, ShopSettings, unique_slug


@admin.register(ShopSettings)
class ShopSettingsAdmin(TranslationAdmin):
    fieldsets = (
        (None, {"fields": ("is_open", "intro")}),
        ("Получение заказа", {"fields": ("pickup_details", "delivery_enabled", "delivery_fee")}),
    )

    def has_add_permission(self, request):
        return not ShopSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect("admin:shop_shopsettings_change", ShopSettings.get_solo().pk)


@admin.register(Category)
class CategoryAdmin(TranslationAdmin):
    list_display = ("name", "slug", "order")
    list_editable = ("order",)
    prepopulated_fields = {"slug": ("name",)}
    search_fields = ("name",)


def _post_only(view):
    def wrapped(self, request, *args, **kwargs):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        return view(self, request, *args, **kwargs)
    wrapped.__name__ = view.__name__
    return wrapped


@admin.register(Product)
class ProductAdmin(TranslationAdmin):
    """Photos are managed by the drag-and-drop gallery on the change page
    (``templates/admin/shop/product_change_form.html`` and
    ``static/shop/admin_product.js``) instead of an inline formset — upload
    several at once, drag to reorder, rotate, delete. The "ИИ" buttons fill
    the name, address, description and SEO fields for review (nothing is
    saved until Save); they appear only with ``SHOP_ANTHROPIC_API_KEY``."""

    change_form_template = "admin/shop/product_change_form.html"

    list_display = ("thumb", "name", "author", "category", "price", "cost_price",
                    "profit_display", "stock", "is_active")
    list_display_links = ("thumb", "name")
    list_editable = ("price", "cost_price", "stock", "is_active")
    list_filter = ("category", "is_active")
    search_fields = ("name", "author", "description")
    prepopulated_fields = {"slug": ("name",)}
    fieldsets = (
        (None, {"fields": ("name", "slug", "category", "author", "description", "is_active")}),
        ("Цена и остаток", {"fields": ("price", "cost_price", "stock")}),
        ("Поисковики (SEO)", {
            "fields": ("seo_title", "seo_description", "seo_keywords"),
            "classes": ("collapse",),
        }),
    )

    class Media:
        css = {"all": ("shop/admin_product.css",)}
        js = ("shop/admin_product.js",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("category").prefetch_related("images")

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = {**(extra_context or {}), "ai_enabled": ai_content.is_enabled()}
        return super().changeform_view(request, object_id, form_url, extra_context)

    @admin.display(description="Фото")
    def thumb(self, obj):
        image = obj.primary_image
        if image:
            return format_html(
                '<img src="{}" alt="" style="height:42px;width:42px;object-fit:cover;border-radius:4px;">',
                image.thumb_url,
            )
        return "—"

    @admin.display(description="Прибыль с единицы")
    def profit_display(self, obj):
        margin = obj.margin_percent
        color = "#1f7a33" if obj.profit >= 0 else "#a12121"
        margin_text = f" ({margin:.0f}%)" if margin is not None else ""
        return format_html('<span style="color:{};font-weight:600;">${}{}</span>',
                           color, f"{obj.profit:.2f}", margin_text)

    # ── Gallery and AI endpoints ─────────────────────────────────────────
    def get_urls(self):
        view = self.admin_site.admin_view
        custom = [
            path("<int:product_id>/gallery/upload/", view(self.gallery_upload_view),
                 name="shop_product_gallery_upload"),
            path("<int:product_id>/gallery/reorder/", view(self.gallery_reorder_view),
                 name="shop_product_gallery_reorder"),
            path("gallery/image/<int:image_id>/delete/", view(self.gallery_delete_image_view),
                 name="shop_product_gallery_delete_image"),
            path("gallery/image/<int:image_id>/rotate/", view(self.gallery_rotate_image_view),
                 name="shop_product_gallery_rotate_image"),
            path("<int:product_id>/ai/description/", view(self.ai_description_view),
                 name="shop_product_ai_description"),
            path("<int:product_id>/ai/seo/", view(self.ai_seo_view),
                 name="shop_product_ai_seo"),
            path("<int:product_id>/ai/title/", view(self.ai_title_view),
                 name="shop_product_ai_title"),
            path("<int:product_id>/ai/slug/", view(self.ai_slug_view),
                 name="shop_product_ai_slug"),
        ]
        return custom + super().get_urls()

    def _product_for_change(self, request, product_id):
        """The product, if this user may change products at all."""
        product = get_object_or_404(Product, pk=product_id)
        if not self.has_change_permission(request, product):
            return None
        return product

    @staticmethod
    def _unique_slug(base_slug, exclude_pk=None):
        return unique_slug(Product, base_slug, exclude_pk, fallback="item")

    @staticmethod
    def _language(request):
        return "en" if request.POST.get("language") == "en" else "ru"

    @staticmethod
    def _forbidden():
        return JsonResponse({"ok": False, "error": "Нет прав на изменение товаров."}, status=403)

    @_post_only
    def gallery_upload_view(self, request, product_id):
        product = self._product_for_change(request, product_id)
        if product is None:
            return self._forbidden()
        files = request.FILES.getlist("images")
        if not files:
            return JsonResponse({"ok": False, "error": "Файлы не выбраны."}, status=400)

        start = (ProductImage.objects.filter(product=product)
                 .order_by("-order").values_list("order", flat=True).first() or 0) + 1
        created, errors = 0, []
        for i, uploaded in enumerate(files):
            try:
                ProductImage.objects.create(product=product, image=prepare_upload(uploaded),
                                            order=start + i)
                created += 1
            except ImageRejected as exc:
                errors.append(f"{uploaded.name}: {exc}")
        return JsonResponse({"ok": created > 0, "created": created, "errors": errors},
                            status=200 if created else 400)

    @_post_only
    def gallery_delete_image_view(self, request, image_id):
        image = get_object_or_404(ProductImage, pk=image_id)
        if not self.has_change_permission(request, image.product):
            return self._forbidden()
        image.image.delete(save=False)
        image.delete()
        return JsonResponse({"ok": True})

    @_post_only
    def gallery_reorder_view(self, request, product_id):
        if self._product_for_change(request, product_id) is None:
            return self._forbidden()
        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"ok": False, "error": "Неверный JSON."}, status=400)
        order = payload.get("order") if isinstance(payload, dict) else None
        if not isinstance(order, list):
            return JsonResponse({"ok": False, "error": "Нужен список order."}, status=400)
        for index, image_id in enumerate(order):
            ProductImage.objects.filter(pk=image_id, product_id=product_id).update(order=index)
        return JsonResponse({"ok": True})

    @_post_only
    def gallery_rotate_image_view(self, request, image_id):
        image = get_object_or_404(ProductImage, pk=image_id)
        if not self.has_change_permission(request, image.product):
            return self._forbidden()
        try:
            payload = json.loads(request.body or b"{}")
        except ValueError:
            payload = {}
        clockwise = not (isinstance(payload, dict) and payload.get("direction") == "left")
        try:
            image.rotate(clockwise=clockwise)
        except (OSError, ValueError) as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        return JsonResponse({"ok": True, "src": image.thumb_url})

    # ── AI copywriting ───────────────────────────────────────────────────
    def _ai(self, request, product_id, make):
        product = self._product_for_change(request, product_id)
        if product is None:
            return self._forbidden()
        try:
            return JsonResponse({"ok": True, **make(product)})
        except ProductAIError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    @_post_only
    def ai_description_view(self, request, product_id):
        """The rewritten description as JSON; the page puts it in the field."""
        return self._ai(request, product_id, lambda product: {
            "description": generate_description(
                product, request.POST.get("current_description", ""), self._language(request)),
        })

    @_post_only
    def ai_seo_view(self, request, product_id):
        return self._ai(request, product_id,
                        lambda product: generate_seo(product, self._language(request)))

    @_post_only
    def ai_title_view(self, request, product_id):
        return self._ai(request, product_id, lambda product: {
            "title": generate_title(product, request.POST.get("current_title", ""),
                                    self._language(request)),
        })

    @_post_only
    def ai_slug_view(self, request, product_id):
        """A suggested slug, already made unique against other products."""
        return self._ai(request, product_id, lambda product: {
            "slug": self._unique_slug(generate_slug(product, request.POST.get("current_title", "")),
                                      exclude_pk=product.pk),
        })


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    fields = ("product", "product_name", "unit_price", "quantity", "line_total_display")
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    @admin.display(description="Сумма")
    def line_total_display(self, obj):
        return f"${obj.line_total:.2f}"


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("order_number", "customer_name", "email", "fulfillment_method",
                    "total", "status", "created_at")
    list_filter = ("status", "fulfillment_method", "created_at")
    search_fields = ("order_number", "customer_name", "email", "phone")
    readonly_fields = ("order_number", "customer_name", "email", "phone", "fulfillment_method",
                       "delivery_address", "notes", "subtotal", "delivery_fee", "total",
                       "square_payment_id", "created_at")
    fields = ("order_number", "status", "customer_name", "email", "phone",
              "fulfillment_method", "delivery_address", "notes",
              "subtotal", "delivery_fee", "total", "square_payment_id", "created_at")
    inlines = [OrderItemInline]
    actions = ["mark_fulfilled"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="Отметить выбранные заказы выданными")
    def mark_fulfilled(self, request, queryset):
        updated = queryset.update(status=Order.STATUS_FULFILLED)
        if request is not None:
            self.message_user(request, f"Отмечено выданными: {updated}.", messages.SUCCESS)
