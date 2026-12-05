"""The store's public pages: the catalogue, a product, the cart, checkout
and the order confirmation. Ported from St Nina's ``shop/views.py``.

Checkout pays through ``payments.square.charge_once`` and goes through the
same card-testing guard as the donation form (``payments.attempts``,
counted per visitor address by ``payments.client_ip``): a store order is a
card form like any other.
"""
import json
import logging
from decimal import Decimal

import requests
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, F, Q
from django.db.models.functions import Greatest
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from payments import attempts, square
from payments.mail import notify_office, send_mail_logged, site_settings
from payments.models import KIND_SHOP

from .cart import Cart
from .models import Category, Order, OrderItem, Product, ShopSettings, _order_number

logger = logging.getLogger(__name__)

LAST_ORDER_KEY = "last_order_number"
MAX_QUANTITY = 99


def _settings():
    return ShopSettings.get_solo()


def _quantity(raw, default=1):
    try:
        return max(0, min(int(raw), MAX_QUANTITY))
    except (TypeError, ValueError):
        return default


def _closed_redirect():
    return redirect("shop:index")


def shop_index(request):
    config = _settings()
    if not config.is_open:
        return render(request, "shop/index.html", {"closed": True, "shop": config})
    categories = Category.objects.annotate(
        product_count=Count("products", filter=Q(products__is_active=True))
    ).filter(product_count__gt=0)
    products = (Product.objects.filter(is_active=True)
                .select_related("category").prefetch_related("images"))

    active_category = None
    category_slug = request.GET.get("category")
    if category_slug:
        active_category = get_object_or_404(Category, slug=category_slug)
        products = products.filter(category=active_category)

    return render(request, "shop/index.html", {
        "shop": config,
        "categories": categories,
        "products": products,
        "active_category": active_category,
        "total_product_count": Product.objects.filter(is_active=True).count(),
        "cart_count": len(Cart(request)),
    })


def product_detail(request, slug):
    if not _settings().is_open:
        return _closed_redirect()
    product = get_object_or_404(
        Product.objects.select_related("category").prefetch_related("images"),
        slug=slug, is_active=True,
    )
    return render(request, "shop/product_detail.html", {
        "product": product,
        "images": list(product.images.all()),
        "cart_count": len(Cart(request)),
    })


def cart_view(request):
    if not _settings().is_open:
        return _closed_redirect()
    cart = Cart(request)
    return render(request, "shop/cart.html", {"cart": cart, "items": list(cart)})


def _safe_next(request, fallback):
    """Back to the page the form came from, if it is one of ours."""
    from django.utils.http import url_has_allowed_host_and_scheme

    target = request.POST.get("next") or ""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                  require_https=request.is_secure()):
        return target
    return reverse(fallback)


@require_POST
def cart_add(request, product_id):
    if not _settings().is_open:
        return _closed_redirect()
    product = get_object_or_404(Product, pk=product_id, is_active=True)
    quantity = max(1, _quantity(request.POST.get("quantity", 1)))
    if product.in_stock:
        Cart(request).add(product, quantity)
        messages.success(request, _("«%(name)s» в корзине.") % {"name": product.name})
    else:
        messages.error(request, _("«%(name)s» сейчас нет в наличии.") % {"name": product.name})
    return redirect(_safe_next(request, "shop:cart"))


@require_POST
def cart_update(request, product_id):
    product = get_object_or_404(Product, pk=product_id)
    Cart(request).set_quantity(product, _quantity(request.POST.get("quantity", 1)))
    return redirect("shop:cart")


@require_POST
def cart_remove(request, product_id):
    product = get_object_or_404(Product, pk=product_id)
    Cart(request).remove(product)
    return redirect("shop:cart")


@ensure_csrf_cookie
def checkout(request):
    config = _settings()
    if not config.is_open:
        return _closed_redirect()
    cart = Cart(request)
    items = list(cart)
    if not items:
        messages.info(request, _("Корзина пуста."))
        return redirect("shop:index")
    return render(request, "shop/checkout.html", {
        "shop": config,
        "cart": cart,
        "items": items,
        "subtotal": cart.subtotal,
        "delivery_fee": config.delivery_fee if config.delivery_enabled else Decimal("0"),
        **square.page_context(),
    })


def _item_lines(order, localized=False):
    """The order's lines for a letter. The stored name is the Russian one
    (the office's record); ``localized`` names a product that still exists
    in the active language instead, for the buyer's receipt."""
    def name(item):
        return item.product.name if localized and item.product else item.product_name
    return "\n".join(f"  {item.quantity} × {name(item)} — ${item.line_total:.2f}"
                     for item in order.items.select_related("product"))


def _notify_new_order(order, config):
    """The office's notice (in Russian) and the customer's receipt (in the
    language the order was placed in). Mail never fails the order."""
    with translation.override("ru"):
        lines = _item_lines(order)
        fulfillment = str(dict(Order.FULFILLMENT_CHOICES).get(order.fulfillment_method, ""))
        body = (
            f"Новый заказ в лавке {order.order_number}\n\n"
            f"Покупатель: {order.customer_name}\n"
            f"E-mail: {order.email}\n"
            f"Телефон: {order.phone or 'не указан'}\n"
            f"Получение: {fulfillment}\n"
        )
        if order.fulfillment_method == Order.FULFILLMENT_DELIVERY:
            body += f"Адрес доставки: {order.delivery_address}\n"
        body += (
            f"\nТовары:\n{lines}\n\n"
            f"Товары: ${order.subtotal:.2f}\n"
            f"Доставка: ${order.delivery_fee:.2f}\n"
            f"Итого: ${order.total:.2f}\n"
            f"Примечание: {order.notes or '—'}\n"
            f"Платёж в Square: {order.square_payment_id}\n"
        )
        notify_office(subject=f"Новый заказ в лавке {order.order_number} — ${order.total:.2f}",
                      message=body)

    parish = site_settings().parish_name
    if order.fulfillment_method == Order.FULFILLMENT_DELIVERY:
        how = _("Мы доставим заказ по указанному адресу.")
    else:
        how = _("Заказ можно будет забрать в храме.")
        if config.pickup_details:
            how += " " + config.pickup_details
    message = "\n".join([
        _("Здравствуйте, %(name)s!") % {"name": order.customer_name},
        "",
        _("Спасибо за заказ %(number)s в церковной лавке.") % {"number": order.order_number},
        "",
        _item_lines(order, localized=True),
        "",
        _("Товары: $%(sum)s") % {"sum": f"{order.subtotal:.2f}"},
        _("Доставка: $%(sum)s") % {"sum": f"{order.delivery_fee:.2f}"},
        _("Итого: $%(sum)s") % {"sum": f"{order.total:.2f}"},
        "",
        how,
        "",
        _("Храни вас Господь!"),
        parish,
    ])
    send_mail_logged(subject=_("Ваш заказ в церковной лавке — %(parish)s") % {"parish": parish},
                     message=message, recipient_list=[order.email])


def _error(message, status=400):
    return JsonResponse({"success": False, "error": message}, status=status)


def checkout_pay(request):
    """POST JSON ``{source_id, customer_name, email, phone,
    fulfillment_method, delivery_address, notes}``; the amount is worked out
    here from the session's cart, never taken from the browser."""
    if request.method != "POST":
        return _error(_("Метод не поддерживается."), 405)
    config = _settings()
    if not config.is_open:
        return _error(_("Лавка сейчас закрыта."), 503)
    if not square.is_configured():
        return _error(_("Оплата онлайн пока не настроена."), 503)

    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _error(_("Неверный запрос."))
    if not isinstance(data, dict):
        return _error(_("Неверный запрос."))

    def text(key, limit):
        value = data.get(key)
        return value.strip()[:limit] if isinstance(value, str) else ""

    source_id = text("source_id", 500)
    customer_name = text("customer_name", 150)
    email = text("email", 254)
    phone = text("phone", 30)
    fulfillment_method = text("fulfillment_method", 10)
    delivery_address = text("delivery_address", 1000)
    notes = text("notes", 2000)

    if not customer_name:
        return _error(_("Пожалуйста, укажите ваше имя."))
    try:
        validate_email(email)
    except ValidationError:
        return _error(_("Пожалуйста, укажите правильный e-mail."))
    allowed = {Order.FULFILLMENT_PICKUP}
    if config.delivery_enabled:
        allowed.add(Order.FULFILLMENT_DELIVERY)
    if fulfillment_method not in allowed:
        return _error(_("Пожалуйста, выберите, как получить заказ."))
    if fulfillment_method == Order.FULFILLMENT_DELIVERY and not delivery_address:
        return _error(_("Пожалуйста, укажите адрес доставки."))
    if not source_id:
        return _error(_("Нет платёжного токена."))

    cart = Cart(request)
    items = list(cart)
    if not items:
        return _error(_("Корзина пуста."))
    for item in items:
        if item["quantity"] > item["product"].stock:
            return _error(_("Простите, «%(name)s» осталось только %(count)d шт. "
                            "Пожалуйста, измените количество в корзине.")
                          % {"name": item["product"].name, "count": item["product"].stock})

    subtotal = sum((item["line_total"] for item in items), Decimal("0"))
    delivery_fee = config.delivery_fee if fulfillment_method == Order.FULFILLMENT_DELIVERY else Decimal("0")
    total = subtotal + delivery_fee
    amount_cents = int((total * 100).to_integral_value())
    if amount_cents < 1:
        return _error(_("Сумма заказа должна быть не меньше $0.01."))

    attempt = attempts.reserve(request, kind=KIND_SHOP, amount=total)
    if attempt is None:
        return attempts.too_many_response()

    order_number = _order_number()
    with translation.override("ru"):
        note = f"Заказ в лавке {order_number} — {site_settings().parish_name}"
    try:
        ok, err, payment_id = square.charge_once(source_id, amount_cents, note=note)
    except requests.RequestException as exc:
        attempts.finish(attempt, False, type(exc).__name__)
        logger.warning("Store checkout: Square unreachable: %s", exc)
        return _error(_("Не удалось связаться с платёжной системой. Попробуйте ещё раз."), 502)
    attempts.finish(attempt, ok, err)
    if not ok:
        return _error(err)

    with transaction.atomic():
        order = Order.objects.create(
            order_number=order_number,
            customer_name=customer_name,
            email=email,
            phone=phone,
            fulfillment_method=fulfillment_method,
            delivery_address=delivery_address if fulfillment_method == Order.FULFILLMENT_DELIVERY else "",
            notes=notes,
            subtotal=subtotal,
            delivery_fee=delivery_fee,
            total=total,
            status=Order.STATUS_PAID,
            square_payment_id=payment_id,
        )
        for item in items:
            OrderItem.objects.create(
                order=order,
                product=item["product"],
                # The office's record keeps the Russian name.
                product_name=item["product"].name_ru or item["product"].name,
                unit_price=item["unit_price"],
                quantity=item["quantity"],
            )
            # Clamp at 0 rather than locking rows — the money is already
            # captured, so a rare concurrent oversell needs a call to the
            # customer, not a rollback of the charge.
            Product.objects.filter(pk=item["product"].pk).update(
                stock=Greatest(F("stock") - item["quantity"], 0))

    cart.clear()
    request.session[LAST_ORDER_KEY] = order.order_number
    _notify_new_order(order, config)
    return JsonResponse({"success": True, "redirect_url": reverse("shop:order_confirmation")})


@never_cache
def order_confirmation(request):
    """Shown only to the session that placed the order — the order number is
    kept in the session, never in the address."""
    order_number = request.session.get(LAST_ORDER_KEY)
    order = None
    if order_number:
        order = Order.objects.filter(order_number=order_number).prefetch_related("items__product").first()
    if not order:
        return redirect("shop:index")
    return render(request, "shop/order_confirmation.html", {"order": order, "shop": _settings()})
