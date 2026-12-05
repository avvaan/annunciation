"""Online giving: Square donations (one-time and recurring), the card-testing
guard's attempt log, pledges per year, and the settings the office edits.

Ported from St Nina's ``main`` app (DonationRecord, PaymentAttempt,
PledgeSubmission). What differs here:

* labels are Russian (English through the .po);
* a donation that carries a record of another app (commemoration names, a
  Sorocoust) points at it through a generic relation instead of two foreign
  keys into St Nina's commemoration models — the commemorations app is owned
  by another area and has its own models (see ``payments/purposes.py``);
* the fixed prices (prosphora, Sorocoust), the preset amounts and the pledge
  campaign year are edited in the admin (``PaymentSettings``), not written
  into the code as St Nina's parish facts.
"""
from decimal import Decimal

from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import SingletonModel

# ── What a gift is for ───────────────────────────────────────────────────────
# The keys are St Nina's: the commemorations page sends them to /donate/pay/
# as ``purpose`` and must keep working unchanged.
PURPOSE_GENERAL = "general"
PURPOSE_COMMEMORATION = "commemoration"
PURPOSE_PROSPHORA = "prosphora"
PURPOSE_SOROCOUST = "sorocoust_40"
PURPOSE_CHOICES = [
    (PURPOSE_GENERAL, _("Пожертвование на приход")),
    (PURPOSE_COMMEMORATION, _("Пожертвование с записками")),
    (PURPOSE_PROSPHORA, _("Просфора")),
    (PURPOSE_SOROCOUST, _("Сорокоуст — поминовение на 40 литургиях")),
]

KIND_ONE_TIME = "one-time"
KIND_RECURRING = "recurring"
KIND_SHOP = "shop"
KIND_CHOICES = [
    (KIND_ONE_TIME, _("Разовое")),
    (KIND_RECURRING, _("Регулярное")),
]
# PaymentAttempt also logs the shop's card payments: one allowance per
# address for every card handed to Square on this site.
ATTEMPT_KIND_CHOICES = KIND_CHOICES + [(KIND_SHOP, _("Заказ в лавке"))]

FREQUENCY_CHOICES = [
    ("weekly", _("Еженедельно")),
    ("monthly", _("Ежемесячно")),
    ("annual", _("Ежегодно")),
]


def _parse_amounts(text):
    """'25, 50, 100' → [Decimal('25'), ...]; anything unreadable is skipped."""
    amounts = []
    for piece in (text or "").replace(";", ",").split(","):
        piece = piece.strip().lstrip("$").replace(" ", "")
        if not piece:
            continue
        try:
            value = Decimal(piece)
        except ArithmeticError:
            continue
        if value.is_finite() and value > 0 and value not in amounts:
            amounts.append(value)
    return amounts


class PaymentSettings(SingletonModel):
    """What the office sets for online giving, on one admin screen.

    The Square keys stay in the environment (they are secrets and switch the
    whole thing on); everything a secretary might want to change without a
    developer is here.
    """

    preset_amounts = models.CharField(
        "Суммы-кнопки на странице пожертвования", max_length=200,
        default="25, 50, 100, 250, 500",
        help_text="Через запятую, в долларах. Кнопки меньше минимальной суммы "
                  "(DONATION_MIN_AMOUNT) не показываются.",
    )
    prosphora_price = models.DecimalField(
        "Цена одной просфоры", max_digits=8, decimal_places=2,
        null=True, blank=True,
        help_text="Пусто — просфору нельзя заказать с сайта.",
    )
    prosphora_max_count = models.PositiveSmallIntegerField(
        "Сколько просфор можно заказать за раз", default=2,
    )
    sorocoust_price = models.DecimalField(
        "Пожертвование за сорокоуст", max_digits=8, decimal_places=2,
        null=True, blank=True,
        help_text="Пусто — сорокоуст нельзя оплатить с сайта.",
    )
    sorocoust_max_names = models.PositiveSmallIntegerField(
        "Имён в одном списке сорокоуста, не больше", default=4,
        help_text="Отдельно для списка о здравии и о упокоении.",
    )
    pledges_open = models.BooleanField(
        "Принимать обещания на год с сайта", default=True,
    )
    pledge_year = models.PositiveSmallIntegerField(
        "Год текущей кампании обещаний", null=True, blank=True,
        help_text="Пусто — по правилу: в ноябре и декабре обещают на следующий "
                  "год, в остальные месяцы — на текущий.",
    )

    class Meta:
        verbose_name = "Настройки онлайн-пожертвований"
        verbose_name_plural = "Настройки онлайн-пожертвований"

    def __str__(self):
        return "Настройки онлайн-пожертвований"

    @property
    def preset_amount_list(self):
        return _parse_amounts(self.preset_amounts)

    def prosphora_amounts(self):
        """The exact amounts a prosphora offering may be: price × 1..max."""
        if not self.prosphora_price or self.prosphora_price <= 0:
            return []
        count = max(self.prosphora_max_count or 1, 1)
        return [self.prosphora_price * n for n in range(1, count + 1)]

    def sorocoust_amounts(self):
        if not self.sorocoust_price or self.sorocoust_price <= 0:
            return []
        return [self.sorocoust_price]


class DonationRecord(models.Model):
    """A log of online donations made through Square.

    One-time gifts store ``square_payment_id``; recurring gifts store
    ``square_subscription_id`` (Square then bills the schedule automatically).
    This is a convenience log for the parish — Square remains the source of
    truth. A recurring donor is emailed a signed link that cancels their own
    subscription (``payments/cancel.py``); ``cancelled_at`` records it.
    """

    kind = models.CharField("Вид", max_length=12, choices=KIND_CHOICES, default=KIND_ONE_TIME)
    purpose = models.CharField(
        "Назначение", max_length=40, choices=PURPOSE_CHOICES, default=PURPOSE_GENERAL,
    )
    amount = models.DecimalField("Сумма, $", max_digits=10, decimal_places=2)
    frequency = models.CharField(
        "Периодичность", max_length=12, choices=FREQUENCY_CHOICES, blank=True,
    )
    email = models.EmailField("E-mail жертвователя", blank=True)

    # The record of another app this gift came with — the commemoration
    # names it was offered for, a Sorocoust. Generic, so this app needs no
    # migration dependency on the commemorations app.
    linked_type = models.ForeignKey(
        ContentType, verbose_name="Связанная запись (тип)",
        null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    linked_id = models.PositiveBigIntegerField("Связанная запись (номер)", null=True, blank=True)
    linked_object = GenericForeignKey("linked_type", "linked_id")

    square_payment_id = models.CharField("Square: платёж", max_length=64, blank=True)
    square_subscription_id = models.CharField("Square: подписка", max_length=64, blank=True)
    square_customer_id = models.CharField("Square: покупатель", max_length=64, blank=True)

    # A recurring gift that has been stopped: when, and the date Square gave
    # as its end (the close of the period already paid for).
    cancelled_at = models.DateTimeField("Остановлено", null=True, blank=True)
    cancel_effective = models.DateField("Оплачено до", null=True, blank=True)

    created_at = models.DateTimeField("Когда", auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Онлайн-пожертвование"
        verbose_name_plural = "Онлайн-пожертвования"

    def __str__(self):
        purpose = "" if self.purpose == PURPOSE_GENERAL else f" — {self.get_purpose_display()}"
        if self.kind == KIND_RECURRING:
            return f"${self.amount} {self.get_frequency_display().lower()} — {self.email or 'регулярное'}{purpose}"
        return f"${self.amount} разово{purpose}"

    @property
    def is_live_recurring(self):
        return (self.kind == KIND_RECURRING and not self.cancelled_at
                and bool(self.square_subscription_id))


class PaymentAttempt(models.Model):
    """Every time the site hands a card to Square — accepted or declined.

    Two jobs. It is the counter behind the attempt limit
    (``PAYMENT_ATTEMPTS_PER_HOUR`` per address in a rolling hour, see
    ``payments/attempts.py``) — kept in the database because the cache is per
    worker process and would forget across workers and restarts. And it is
    the record of what was tried: a declined card would otherwise leave no
    trace at all, so a card-testing run would be visible only in the Square
    dashboard.

    A row is written only once the request has passed every check and is
    about to call Square; a request refused by the limit itself is not stored.

    ``client_key`` is what the limit counts: the visitor's IPv4 address, the
    /64 of an IPv6 address, or ``unknown`` when the visitor cannot be told.
    ``ip`` is the visitor's full address, for reading the log. Both come from
    ``payments.client_ip.client_key()``.
    """

    client_key = models.CharField("Учтено как", max_length=64)
    ip = models.CharField("Адрес", max_length=64, blank=True)
    created_at = models.DateTimeField("Когда", default=timezone.now)
    kind = models.CharField("Вид", max_length=12, choices=ATTEMPT_KIND_CHOICES,
                            default=KIND_ONE_TIME)
    purpose = models.CharField("Назначение", max_length=40, choices=PURPOSE_CHOICES,
                               default=PURPOSE_GENERAL, blank=True)
    frequency = models.CharField("Периодичность", max_length=12,
                                 choices=FREQUENCY_CHOICES, blank=True)
    amount = models.DecimalField("Сумма, $", max_digits=10, decimal_places=2)
    succeeded = models.BooleanField("Принят", default=False)
    error = models.CharField("Ответ Square", max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["client_key", "created_at"],
                                name="payments_att_key_created")]
        verbose_name = "Попытка оплаты картой"
        verbose_name_plural = "Попытки оплаты картой"

    def __str__(self):
        outcome = "принят" if self.succeeded else "отклонён"
        return f"{self.ip or self.client_key} — ${self.amount} {self.kind} — {outcome}"


# ── Pledges ──────────────────────────────────────────────────────────────────
def campaign_year(today=None):
    """The year a pledge made today is for.

    The office can set it outright (``PaymentSettings.pledge_year``) while a
    campaign is running. Otherwise a pledge made in November or December is
    for the coming year and one made earlier is for this year — St Nina's
    rule for when no pledge letter is out (its letters are not ported).
    """
    configured = PaymentSettings.get_solo().pledge_year
    if configured:
        return configured
    if today is None:
        today = timezone.localdate()
    return today.year + 1 if today.month >= 11 else today.year


def default_pledge_year():
    return campaign_year()


class PledgeSubmission(models.Model):
    """One household's pledge for one year — made online at /pledge/, or
    written on a paper pledge card and entered by the office (in the admin or
    through the pledges API, ``payments/pledges_api.py``).

    ``year`` is the year pledged FOR, not the year the pledge was made: a card
    signed in November 2026 is a 2027 pledge, even when giving starts in
    December. ``annual_total`` puts weekly, monthly and yearly pledges on one
    scale so years can be compared. Amounts are seen only in the admin.
    """

    FREQUENCY_CHOICES = [
        ("weekly", _("Еженедельно")),
        ("monthly", _("Ежемесячно")),
        ("annually", _("Ежегодно")),
    ]
    # How many times a year each frequency gives — annual_total = amount × this.
    PERIODS_PER_YEAR = {"weekly": 52, "monthly": 12, "annually": 1}
    METHOD_CHOICES = [
        ("check", _("Чек")),
        ("card", _("Карта / Apple Pay / Google Pay")),
        ("zelle", "Zelle"),
        ("paypal", "PayPal"),
        ("cash", _("Наличные")),
        # The paper card's own boxes ("Online, recurring" / "Bank auto-pay").
        # The online form keeps offering only the five above.
        ("online", _("Онлайн, регулярно")),
        ("bank_autopay", _("Автоплатёж из банка")),
    ]
    ONLINE_FORM_METHODS = ("check", "card", "zelle", "paypal", "cash")

    SOURCE_ONLINE = "online"
    SOURCE_PAPER = "paper"
    SOURCE_CHOICES = [
        (SOURCE_ONLINE, _("Форма на сайте")),
        (SOURCE_PAPER, _("Бумажная карточка")),
    ]

    # "I would like to help with" — the boxes of a paper pledge card. Generic
    # parish work, not St Nina's own festivals.
    HELP_CHOICES = [
        ("festival", _("Приходские праздники и ярмарки")),
        ("sunday_school", _("Воскресная школа")),
        ("coffee_hour", _("Трапеза после службы")),
        ("choir", _("Хор")),
        ("cleaning", _("Уборка храма")),
        ("building", _("Строительство и ремонт")),
    ]

    year = models.PositiveSmallIntegerField(
        "Год обещания", default=default_pledge_year, db_index=True,
        help_text="Год, НА который обещано (карточка, подписанная в ноябре 2026, — обещание на 2027).",
    )
    first_name = models.CharField(_("Имя"), max_length=100)
    last_name = models.CharField(_("Фамилия"), max_length=100)
    co_signers = models.CharField(
        "Подписали вместе", max_length=200, blank=True,
        help_text="Другие члены семьи, подписавшие то же обещание.",
    )
    email = models.EmailField(_("E-mail"), blank=True)
    phone = models.CharField(_("Телефон"), max_length=30, blank=True)
    address = models.CharField("Адрес", max_length=255, blank=True)
    amount = models.DecimalField(_("Сумма, $"), max_digits=10, decimal_places=2)
    frequency = models.CharField(
        _("Как часто"), max_length=20, choices=FREQUENCY_CHOICES, default="monthly",
    )
    annual_total = models.DecimalField(
        "Всего за год, $", max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Пусто — считается при сохранении: еженедельно ×52, "
                  "ежемесячно ×12, ежегодно ×1.",
    )
    method = models.CharField(
        _("Как будете жертвовать"), max_length=20, choices=METHOD_CHOICES, default="check",
        help_text="Основной способ; если на карточке отмечено несколько, "
                  "остальные — в примечании.",
    )
    start_date = models.DateField(_("С какого числа"), blank=True, null=True)
    help_with = models.JSONField(
        "Хочу помогать", default=list, blank=True,
        help_text="Что отмечено на карточке.",
    )
    help_other = models.CharField("Хочу помогать (другое)", max_length=200, blank=True)
    source = models.CharField(
        "Откуда", max_length=10, choices=SOURCE_CHOICES, default=SOURCE_ONLINE, db_index=True,
    )
    signed_on = models.DateField(
        "Дата на карточке", blank=True, null=True,
    )
    notes = models.TextField(_("Примечание"), blank=True)
    submitted_at = models.DateTimeField("Получено", auto_now_add=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = "Обещание (pledge)"
        verbose_name_plural = "Обещания (pledges)"

    def __str__(self):
        return f"{self.first_name} {self.last_name} — ${self.amount}/{self.frequency} ({self.year})"

    @classmethod
    def compute_annual_total(cls, amount, frequency):
        """amount × the frequency's periods a year, or None if either is missing."""
        periods = cls.PERIODS_PER_YEAR.get(frequency)
        if amount is None or periods is None:
            return None
        return amount * periods

    @property
    def help_with_labels(self):
        labels = dict(self.HELP_CHOICES)
        items = [str(labels.get(key, key)) for key in (self.help_with or [])]
        if self.help_other:
            items.append(self.help_other)
        return items

    def save(self, *args, **kwargs):
        if self.annual_total is None:
            self.annual_total = self.compute_annual_total(self.amount, self.frequency)
        super().save(*args, **kwargs)
