"""The parish store: categories, products with a photo gallery, and paid
orders. Ported from St Nina's ``shop`` app.

Differences from St Nina, all because this site is not that one:

* Russian first. Names, descriptions and SEO fields are translated with
  modeltranslation (``shop/translation.py``); slugs keep Cyrillic when the
  admin's own transliteration did not run, as ministries' slugs do.
* Photos live on the site's own media storage (St Nina used ImageKit and its
  URL transforms for thumbnails). Uploads are shrunk once, on the way in
  (``shop/images.py``), so a phone photo does not cost a parishioner's phone
  several megabytes per product card.
* The delivery fee is a setting in the admin (``ShopSettings``), not a
  constant in the code.
"""
import os
import uuid
from decimal import Decimal
from io import BytesIO

from django.core.files.base import ContentFile
from django.db import models
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from core.models import SingletonModel

# Paths under /shop/ that a product slug must never take.
RESERVED_SLUGS = {"cart", "checkout", "order"}


def unique_slug(model, text, exclude_pk=None, fallback="item", max_length=220):
    """A slug for ``text`` not yet used by another row of ``model``."""
    base = (slugify(text or "", allow_unicode=True) or fallback)[: max_length - 4].strip("-") or fallback
    others = model.objects.all()
    if exclude_pk:
        others = others.exclude(pk=exclude_pk)
    slug, i = base, 2
    while slug in RESERVED_SLUGS or others.filter(slug=slug).exists():
        slug = f"{base}-{i}"
        i += 1
    return slug


class ShopSettings(SingletonModel):
    """The store's few settings, on one admin screen."""

    is_open = models.BooleanField(
        "Лавка открыта", default=True,
        help_text="Снимите галочку, чтобы спрятать лавку с сайта, ничего не удаляя.",
    )
    intro = models.TextField(
        "Вступление", blank=True,
        help_text="Пара строк над списком товаров (необязательно).",
    )
    pickup_details = models.TextField(
        "Где и когда забрать заказ", blank=True,
        help_text="Показывается при оформлении и в письме покупателю, например: "
                  "«в свечной лавке после воскресной литургии».",
    )
    delivery_enabled = models.BooleanField(
        "Доставка", default=False,
        help_text="Предлагать доставку. Без неё заказ забирают в храме.",
    )
    delivery_fee = models.DecimalField(
        "Стоимость доставки, $", max_digits=6, decimal_places=2, default=Decimal("0"),
        help_text="Фиксированная сумма к заказу с доставкой. Самовывоз из храма бесплатный.",
    )

    class Meta:
        verbose_name = "Настройки лавки"
        verbose_name_plural = "Настройки лавки"

    def __str__(self):
        return "Настройки лавки"


class Category(models.Model):
    name = models.CharField("Название", max_length=100)
    slug = models.SlugField("Адрес (slug)", max_length=110, unique=True, blank=True, allow_unicode=True)
    order = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["order", "name"]
        verbose_name = "Раздел лавки"
        verbose_name_plural = "Разделы лавки"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Category, self.name, self.pk, fallback="category", max_length=110)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Product(models.Model):
    category = models.ForeignKey(
        Category, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="products", verbose_name="Раздел",
    )
    name = models.CharField("Название", max_length=200)
    slug = models.SlugField("Адрес (slug)", max_length=220, unique=True, blank=True, allow_unicode=True)
    author = models.CharField("Автор", max_length=200, blank=True,
                              help_text="Для книг; у остальных товаров оставьте пустым.")
    description = models.TextField("Описание", blank=True)
    price = models.DecimalField("Цена, $", max_digits=8, decimal_places=2)
    cost_price = models.DecimalField(
        "Себестоимость, $", max_digits=8, decimal_places=2, default=Decimal("0"), blank=True,
        help_text="Во что товар обходится приходу (опт, материалы). Покупатели её не "
                  "видят — нужна, чтобы показать прибыль с единицы.",
    )
    stock = models.PositiveIntegerField("Остаток", default=0,
                                        help_text="Сколько есть в наличии. 0 — нет в наличии.")
    is_active = models.BooleanField("Показывать", default=True,
                                    help_text="Снимите, чтобы спрятать товар, не удаляя его.")
    seo_title = models.CharField(
        "SEO: заголовок", max_length=70, blank=True,
        help_text="Заголовок вкладки и поисковой выдачи. Пусто — название товара.",
    )
    seo_description = models.CharField(
        "SEO: описание", max_length=320, blank=True,
        help_text="Описание для поисковиков (~150–160 знаков). Пусто — начало описания.",
    )
    seo_keywords = models.CharField("SEO: ключевые слова", max_length=300, blank=True,
                                    help_text="Через запятую (необязательно).")
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Изменён", auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Товар"
        verbose_name_plural = "Товары"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = unique_slug(Product, self.name, self.pk, fallback="item")
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("shop:product_detail", args=[self.slug])

    @property
    def in_stock(self):
        return self.stock > 0

    @property
    def profit(self):
        """Profit per unit sold — internal only, never shown to customers."""
        return self.price - (self.cost_price or Decimal("0"))

    @property
    def margin_percent(self):
        """Profit as a percentage of the sale price, or None if the price is 0
        (a margin against nothing cannot be expressed)."""
        if not self.price:
            return None
        return (self.profit / self.price) * 100

    @property
    def primary_image(self):
        # images.all() so a prefetch_related("images") is used.
        images = list(self.images.all())
        return images[0] if images else None

    @property
    def image_thumb_url(self):
        image = self.primary_image
        return image.thumb_url if image else ""

    @property
    def image_full_url(self):
        image = self.primary_image
        return image.full_url if image else ""

    @property
    def effective_seo_title(self):
        return (self.seo_title or "").strip() or self.name

    @property
    def effective_seo_description(self):
        return (self.seo_description or "").strip() or strip_tags(self.description or "")[:160]


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images",
                                verbose_name="Товар")
    image = models.ImageField("Фото", upload_to="shop/products/")
    alt_text = models.CharField("Подпись (alt)", max_length=200, blank=True)
    # Lowest order shows first and is the card/detail thumbnail.
    order = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "Фото товара"
        verbose_name_plural = "Фото товаров"

    def __str__(self):
        return self.alt_text or f"Фото {self.pk}"

    # St Nina asked ImageKit for a 400px and a 1200px rendition. Here the
    # stored file is already shrunk on upload, so both are the file itself;
    # the two names stay so templates say which size they mean.
    @property
    def thumb_url(self):
        return self.image.url if self.image else ""

    @property
    def full_url(self):
        return self.image.url if self.image else ""

    def rotate(self, clockwise=True):
        """Rotate the stored photo 90° and save it as a new file (a new name,
        so no browser or proxy keeps showing the old orientation)."""
        from PIL import Image

        self.image.open("rb")
        data = self.image.read()
        self.image.close()

        with Image.open(BytesIO(data)) as im:
            im.load()
            fmt = im.format or "JPEG"
            if im.mode not in ("RGB", "RGBA", "L"):
                im = im.convert("RGB")
            rotated = im.rotate(-90 if clockwise else 90, expand=True)
            buf = BytesIO()
            rotated.save(buf, format=fmt)

        old_name = self.image.name
        storage = self.image.storage
        buf.seek(0)
        self.image.save(os.path.basename(old_name), ContentFile(buf.read()), save=True)
        if old_name and old_name != self.image.name:
            try:
                storage.delete(old_name)
            except OSError:
                pass


def _order_number():
    return uuid.uuid4().hex[:10].upper()


class Order(models.Model):
    """A paid store order. Square is the source of truth for the charge —
    ``square_payment_id`` links back to it for the parish's records."""

    FULFILLMENT_PICKUP = "pickup"
    FULFILLMENT_DELIVERY = "delivery"
    FULFILLMENT_CHOICES = [
        (FULFILLMENT_PICKUP, _("Самовывоз из храма")),
        (FULFILLMENT_DELIVERY, _("Доставка")),
    ]

    STATUS_PENDING = "pending"
    STATUS_PAID = "paid"
    STATUS_FULFILLED = "fulfilled"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PENDING, _("Ждёт оплаты")),
        (STATUS_PAID, _("Оплачен")),
        (STATUS_FULFILLED, _("Выдан")),
        (STATUS_CANCELLED, _("Отменён")),
    ]

    order_number = models.CharField("Номер заказа", max_length=12, unique=True,
                                    default=_order_number, editable=False)
    customer_name = models.CharField("Покупатель", max_length=150)
    email = models.EmailField("E-mail")
    phone = models.CharField("Телефон", max_length=30, blank=True)
    fulfillment_method = models.CharField("Получение", max_length=10, choices=FULFILLMENT_CHOICES,
                                          default=FULFILLMENT_PICKUP)
    delivery_address = models.TextField("Адрес доставки", blank=True)
    notes = models.TextField("Примечание", blank=True)
    subtotal = models.DecimalField("Товары, $", max_digits=9, decimal_places=2, default=0)
    delivery_fee = models.DecimalField("Доставка, $", max_digits=6, decimal_places=2, default=0)
    total = models.DecimalField("Итого, $", max_digits=9, decimal_places=2, default=0)
    status = models.CharField("Состояние", max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING)
    square_payment_id = models.CharField("Платёж в Square", max_length=64, blank=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Заказ"
        verbose_name_plural = "Заказы"

    def __str__(self):
        return f"Заказ {self.order_number}"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items",
                              verbose_name="Заказ")
    product = models.ForeignKey(
        Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items",
        verbose_name="Товар",
    )
    # Denormalized so the order record survives the product being edited or
    # deleted later.
    product_name = models.CharField("Название", max_length=200)
    unit_price = models.DecimalField("Цена, $", max_digits=8, decimal_places=2)
    quantity = models.PositiveIntegerField("Количество")

    class Meta:
        verbose_name = "Позиция заказа"
        verbose_name_plural = "Позиции заказа"

    @property
    def line_total(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f"{self.quantity} × {self.product_name}"
