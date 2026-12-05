"""Записки о поминовении — подача с сайта и печать списка для алтаря.

Устройство отличается от донорского (там два отдельных класса —
разовая записка и сорокоуст). Здесь одна модель с полем `kind` и
счётчиком литургий: разовая записка — это счётчик на 1, сорокоуст —
на 40. Секретарь видит один список вместо двух, а печать проходит
одним и тем же путём.

Здесь же — то, что приход принимает с сайта по той же схеме «форма →
письмо в канцелярию → список в админке»: пожертвования к запискам
(`Offering` — цены, `NoteOffering` — что внесено), заявки на требы
(`ServiceRequest`) и карточки гостей (`Newcomer`).
"""

from datetime import timedelta
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .storage import batch_storage


def split_names(value):
    """Записка — это список имён, по одному в строке."""
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def money(value):
    """Сумма в долларах для людей: 40, а не 40.00; 12.50 — с центами."""
    value = Decimal(value or 0)
    if value == value.to_integral_value():
        return f"{value:.0f}"
    return f"{value:.2f}"


def sorokoust_end(first_service_date, total_liturgies):
    """Сорокоуст читается 40 литургий; при обычном приходском круге
    это примерно 39 недель от первой — дата ориентировочная и нужна
    только чтобы человек понимал срок."""
    if not first_service_date or total_liturgies <= 1:
        return None
    return first_service_date + timedelta(weeks=total_liturgies - 1)


class CommemorationBatch(models.Model):
    """Пачка записок, собранная к одной службе и выведенная в один PDF."""

    class Status(models.TextChoices):
        CREATED = "created", _("Собрана")
        PDF_READY = "pdf_ready", _("PDF готов")
        PRINTED = "printed", _("Напечатана")
        FAILED = "failed", _("Ошибка")

    title = models.CharField(_("Название"), max_length=200, blank=True)
    service_date = models.DateField(_("К службе"), blank=True, null=True)
    pdf_file = models.FileField(
        _("PDF"),
        upload_to="commemorations/batches/",
        storage=batch_storage,
        blank=True,
    )
    status = models.CharField(
        _("Состояние"), max_length=20, choices=Status.choices, default=Status.CREATED
    )
    # Заполняются, когда пачку печатает команда process_commemoration_notes
    # --print: в какую очередь CUPS ушёл лист и что ответил lp.
    printer_name = models.CharField(_("Принтер"), max_length=120, blank=True)
    print_job_id = models.CharField(_("Задание печати"), max_length=200, blank=True)
    error_message = models.TextField(_("Ошибка"), blank=True)
    created_at = models.DateTimeField(_("Собрана"), auto_now_add=True)
    printed_at = models.DateTimeField(_("Напечатана"), blank=True, null=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("пачка записок")
        verbose_name_plural = _("пачки записок")

    def __str__(self):
        if self.title:
            return self.title
        if self.service_date:
            return f"Записки к {self.service_date:%d.%m.%Y}"
        return f"Пачка записок №{self.pk or '—'}"

    @property
    def note_count(self):
        return self.notes.count()

    @property
    def sorokoust_count(self):
        return self.notes.filter(total_liturgies__gt=1).count()


class Commemoration(models.Model):
    """Одна записка: кто подал, кого поминать о здравии и о упокоении."""

    SOROKOUST_LITURGIES = 40

    class Kind(models.TextChoices):
        LITURGY = "liturgy", _("Обедня — на ближайшей литургии")
        SOROKOUST = "sorokoust", _("Сорокоуст — 40 литургий")

    class Status(models.TextChoices):
        PENDING = "pending", _("Ждёт литургии")
        BATCHED = "batched", _("В пачке")
        COMPLETED = "completed", _("Вычитана")

    kind = models.CharField(
        _("Вид поминовения"), max_length=20, choices=Kind.choices, default=Kind.LITURGY
    )
    requester_name = models.CharField(_("Кто подаёт"), max_length=200, blank=True)
    email = models.EmailField(_("E-mail"), blank=True)
    phone = models.CharField(_("Телефон"), max_length=30, blank=True)

    living_names = models.TextField(_("О здравии"), blank=True)
    departed_names = models.TextField(_("О упокоении"), blank=True)
    notes = models.TextField(_("Примечание для священника"), blank=True)

    status = models.CharField(
        _("Состояние"), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    # Связь «многие ко многим», а не ссылка на одну пачку: сорокоуст
    # попадает в сорок разных пачек, и каждая из них должна остаться
    # воспроизводимой — по ней потом пересобирают тот же лист.
    batches = models.ManyToManyField(
        CommemorationBatch,
        verbose_name=_("Пачки"),
        blank=True,
        related_name="notes",
    )

    # Разовая записка — 1 литургия, сорокоуст — 40. Одна механика на оба вида.
    first_service_date = models.DateField(_("Первая литургия"), blank=True, null=True)
    # Последняя литургия сорокоуста. Раньше считалась на лету; теперь
    # хранится, как у донора: её называют человеку при подаче, и секретарь
    # может поправить её, если круг прервётся (праздник, отъезд священника).
    last_service_date = models.DateField(
        _("Последняя литургия"), blank=True, null=True,
        help_text=_("Заполняется сама по первой литургии; поправьте, если круг прервётся."),
    )
    total_liturgies = models.PositiveSmallIntegerField(_("Всего литургий"), default=1)
    printed_count = models.PositiveSmallIntegerField(_("Напечатано раз"), default=0)

    submitted_at = models.DateTimeField(_("Подана"), auto_now_add=True)
    batched_at = models.DateTimeField(_("Взята в пачку"), blank=True, null=True)
    printed_at = models.DateTimeField(_("Напечатана"), blank=True, null=True)
    completed_at = models.DateTimeField(_("Вычитана"), blank=True, null=True)
    # Язык страницы, с которой подана записка: на нём же придёт письмо
    # «имена помянуты».
    language = models.CharField(_("Язык"), max_length=10, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = _("записка")
        verbose_name_plural = _("записки")
        indexes = [models.Index(fields=["status", "kind"])]

    def __str__(self):
        who = self.requester_name or self.email or f"№{self.pk or '—'}"
        return f"{who} — {self.get_kind_display()}"

    def save(self, *args, **kwargs):
        if self.kind == self.Kind.SOROKOUST:
            if self.total_liturgies < self.SOROKOUST_LITURGIES:
                self.total_liturgies = self.SOROKOUST_LITURGIES
        elif not self.pk:
            self.total_liturgies = 1
        if self.last_service_date is None:
            self.last_service_date = sorokoust_end(
                self.first_service_date, self.total_liturgies
            )
        super().save(*args, **kwargs)

    @property
    def living_list(self):
        return split_names(self.living_names)

    @property
    def departed_list(self):
        return split_names(self.departed_names)

    @property
    def name_count(self):
        return len(self.living_list) + len(self.departed_list)

    @property
    def remaining_liturgies(self):
        return max(self.total_liturgies - self.printed_count, 0)

    @property
    def is_active(self):
        """Записку ещё нужно печатать при следующем сборе пачки."""
        return self.completed_at is None and self.remaining_liturgies > 0

    @property
    def is_sorokoust(self):
        return self.total_liturgies > 1

    def mark_printed(self, when=None):
        """Учесть одну вычитанную литургию.

        Сорокоуст с остатком возвращается в очередь — секретарь увидит его
        в том же списке «ждёт литургии», что и свежие записки, и возьмёт в
        следующую пачку вместе с ними.
        """
        now = when or timezone.now()
        self.printed_count = min(self.printed_count + 1, self.total_liturgies)
        self.printed_at = now
        if self.remaining_liturgies == 0:
            self.status = self.Status.COMPLETED
            self.completed_at = now
        else:
            self.status = self.Status.PENDING
        if self.first_service_date is None:
            self.first_service_date = timezone.localdate(now)
        if self.last_service_date is None:
            self.last_service_date = sorokoust_end(
                self.first_service_date, self.total_liturgies
            )
        self.save(update_fields=[
            "printed_count", "printed_at", "status", "completed_at",
            "first_service_date", "last_service_date",
        ])

    def return_to_queue(self):
        """Вернуть записку в очередь — лист потерялся или не был прочитан.

        Ровно на одну литургию: разовая записка снова ждёт печати, у
        сорокоуста, который уже закрылся, открывается последняя литургия.
        Пачки, в которые записка входила, не трогаем — каждая остаётся
        записью о том листе, что был напечатан.
        """
        if self.remaining_liturgies == 0:
            self.printed_count = max(self.total_liturgies - 1, 0)
        self.status = self.Status.PENDING
        self.completed_at = None
        self.batched_at = None
        self.save(update_fields=["printed_count", "status", "completed_at", "batched_at"])


# ─────────────────────────────────────────────────────────────────────────────
# Пожертвования к запискам
#
# Цены задаёт приход в админке, а не код: у донора они были зашиты в
# шаблон и во вьюху оплаты, и каждая их смена была бы правкой программы. Ключи назначения совпадают с донорскими
# (`commemoration`, `prosphora`, `sorocoust_40`) — по ним оплата
# /donate/pay/ понимает, что ей принесли, см. commemorations/offerings.py.
# ─────────────────────────────────────────────────────────────────────────────


class Offering(models.Model):
    """Строка прайса: что можно пожертвовать онлайн вместе с запиской."""

    class Purpose(models.TextChoices):
        COMMEMORATION = "commemoration", _("За записку — сумма на выбор")
        PROSPHORA = "prosphora", _("Просфора и другое с твёрдой ценой")
        SOROCOUST = "sorocoust_40", _("Сорокоуст")

    title = models.CharField(
        _("Название"), max_length=120,
        help_text=_("Как это увидит человек: «Просфора», «Две просфоры», «Сорокоуст»."),
    )
    purpose = models.CharField(
        _("Назначение"), max_length=20, choices=Purpose.choices,
        help_text=_("«За записку» — подсказанная сумма, человек может вписать "
                    "и свою. Остальное — твёрдая цена, оплата другой суммы не пройдёт."),
    )
    amount = models.DecimalField(
        _("Сумма, $"), max_digits=8, decimal_places=2,
        validators=[MinValueValidator(Decimal("1"))],
    )
    max_names = models.PositiveSmallIntegerField(
        _("Не больше имён в списке"), blank=True, null=True,
        help_text=_("Если цена рассчитана на несколько имён — сколько их можно "
                    "вписать о здравии и сколько о упокоении. Пусто — без ограничения."),
    )
    order = models.PositiveIntegerField(_("Порядок"), default=0)
    is_active = models.BooleanField(_("Показывать"), default=True)

    class Meta:
        ordering = ["order", "amount", "pk"]
        verbose_name = _("цена пожертвования")
        verbose_name_plural = _("цены пожертвований")

    def __str__(self):
        return f"{self.title} — ${money(self.amount)}"

    @property
    def is_fixed_price(self):
        return self.purpose != self.Purpose.COMMEMORATION


class NoteOffering(models.Model):
    """Пожертвование, внесённое онлайн вместе с запиской.

    Отдельная строка, а не поля записки: к одной записке можно пожертвовать
    дважды (сначала подать имена, потом на странице подтверждения добавить
    просфору). Журнал всех платежей ведёт оплата; здесь — то, что нужно
    знать про записку: оно же печатается на листе для алтаря.
    """

    note = models.ForeignKey(
        Commemoration, on_delete=models.CASCADE,
        related_name="offerings", verbose_name=_("Записка"),
    )
    purpose = models.CharField(_("Назначение"), max_length=20, choices=Offering.Purpose.choices)
    title = models.CharField(_("Что"), max_length=120, blank=True)
    amount = models.DecimalField(_("Сумма, $"), max_digits=8, decimal_places=2)
    payment_id = models.CharField(_("Платёж Square"), max_length=64, blank=True)
    created_at = models.DateTimeField(_("Внесено"), auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        verbose_name = _("пожертвование с запиской")
        verbose_name_plural = _("пожертвования с записками")

    def __str__(self):
        return f"{self.label} — ${money(self.amount)}"

    @property
    def label(self):
        return self.title or self.get_purpose_display()


# ─────────────────────────────────────────────────────────────────────────────
# Заявки на требы
# ─────────────────────────────────────────────────────────────────────────────


class ServiceRequest(models.Model):
    """Просьба о требе: освятить дом, отслужить молебен или панихиду.

    Онлайн-записи на время нет и не будет: день и час секретарь или
    священник согласуют по телефону. Заявка нужна, чтобы просьба не
    потерялась между звонками и было видно, на каком она шаге.
    """

    class ServiceType(models.TextChoices):
        MOLEBEN = "moleben", _("Молебен")
        PANIKHIDA = "panikhida", _("Панихида")
        HOUSE_BLESSING = "house_blessing", _("Освящение дома")
        CAR_BLESSING = "car_blessing", _("Освящение автомобиля")
        BAPTISM = "baptism", _("Крещение")
        MARRIAGE = "marriage", _("Венчание")
        FUNERAL = "funeral", _("Отпевание")
        OTHER = "other", _("Другое")

    class Status(models.TextChoices):
        PENDING = "pending", _("Новая")
        CONTACTED = "contacted", _("Связались")
        SCHEDULED = "scheduled", _("Назначена")
        COMPLETED = "completed", _("Совершена")
        CANCELLED = "cancelled", _("Отменена")

    # Требы, ради которых священник едет к человеку, — нужен адрес.
    ADDRESS_TYPES = (ServiceType.HOUSE_BLESSING, ServiceType.CAR_BLESSING)
    # Требы, на которых поминают по именам, — нужен список имён.
    NAMES_TYPES = (ServiceType.MOLEBEN, ServiceType.PANIKHIDA)

    requester_name = models.CharField(_("Кто просит"), max_length=200, blank=True)
    email = models.EmailField(_("E-mail"), blank=True)
    phone = models.CharField(_("Телефон"), max_length=30, blank=True)
    service_type = models.CharField(_("Треба"), max_length=20, choices=ServiceType.choices)
    address = models.CharField(_("Адрес"), max_length=300, blank=True)
    names = models.TextField(
        _("Имена"), blank=True,
        help_text=_("По одному имени в строке — для молебна или панихиды."),
    )
    preferred_date = models.DateField(_("Желаемый день"), blank=True, null=True)
    preferred_time_notes = models.CharField(_("Удобное время"), max_length=200, blank=True)
    notes = models.TextField(_("Примечание"), blank=True)

    status = models.CharField(
        _("Состояние"), max_length=20, choices=Status.choices, default=Status.PENDING
    )
    scheduled_date = models.DateField(_("Назначенный день"), blank=True, null=True)
    scheduled_time = models.TimeField(_("Назначенное время"), blank=True, null=True)
    assigned_clergy = models.ForeignKey(
        "core.ClergyMember", blank=True, null=True, on_delete=models.SET_NULL,
        related_name="service_requests", verbose_name=_("Священник"),
    )
    admin_notes = models.TextField(_("Заметки канцелярии"), blank=True)
    # Язык страницы, с которой пришла заявка: на нём же уходят письма просящему.
    language = models.CharField(_("Язык"), max_length=10, blank=True)

    submitted_at = models.DateTimeField(_("Подана"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Изменена"), auto_now=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = _("заявка на требу")
        verbose_name_plural = _("заявки на требы")

    def __str__(self):
        who = self.requester_name or self.email or f"№{self.pk or '—'}"
        return f"{who} — {self.get_service_type_display()} ({self.get_status_display()})"

    @property
    def name_list(self):
        return split_names(self.names)

    @property
    def wants_address(self):
        return self.service_type in self.ADDRESS_TYPES

    @property
    def wants_names(self):
        return self.service_type in self.NAMES_TYPES


# ─────────────────────────────────────────────────────────────────────────────
# Карточки гостей
# ─────────────────────────────────────────────────────────────────────────────


class Newcomer(models.Model):
    """Человек, впервые пришедший в приход, оставил свои контакты, чтобы
    его встретили и ему позвонили.

    Намеренно коротко: после литургии карточку заполняют за минуту —
    имя, почта и телефон обязательны, адрес и день рождения по желанию.
    Это не то же, что обращение со страницы «Впервые здесь?»
    (`core.Inquiry`): там вопрос к приходу, здесь — знакомство, у которого
    есть продолжение: позвонить, встретить, поздравить с днём рождения
    и именинами, позвать в рассылку или на оглашение.
    """

    class Status(models.TextChoices):
        NEW = "new", _("Новый")
        CONTACTED = "contacted", _("Связались")
        WELCOMED = "welcomed", _("Встретили")
        ARCHIVED = "archived", _("В архиве")

    name = models.CharField(_("Имя"), max_length=200)
    email = models.EmailField(_("E-mail"))
    phone = models.CharField(_("Телефон"), max_length=30)
    address = models.CharField(_("Адрес"), max_length=300, blank=True)
    birthday = models.DateField(
        _("День рождения"), blank=True, null=True,
        help_text=_("Чтобы приход мог поздравить с днём рождения и именинами."),
    )
    wants_newsletter = models.BooleanField(_("Присылать новости прихода"), default=True)
    wants_catechesis = models.BooleanField(
        _("Хочет узнать о вере, думает о крещении"), default=False,
    )

    status = models.CharField(
        _("Состояние"), max_length=20, choices=Status.choices, default=Status.NEW
    )
    admin_notes = models.TextField(_("Заметки канцелярии"), blank=True)
    # Ссылка на запись в списке оглашаемых служения катехизаторов
    # (ministries.Inquirer). Номер, а не внешний ключ: модель переносит
    # другой участок работы, и миграция здесь не должна от неё зависеть.
    # См. commemorations/newcomers.py → make_inquirer().
    inquirer_id = models.PositiveIntegerField(_("Запись в оглашении"), blank=True, null=True)
    language = models.CharField(_("Язык"), max_length=10, blank=True)

    submitted_at = models.DateTimeField(_("Оставлена"), auto_now_add=True)
    updated_at = models.DateTimeField(_("Изменена"), auto_now=True)

    class Meta:
        ordering = ["-submitted_at"]
        verbose_name = _("карточка гостя")
        verbose_name_plural = _("карточки гостей")

    def __str__(self):
        return f"{self.name} ({self.get_status_display()})"

    @property
    def age(self):
        if not self.birthday:
            return None
        today = timezone.localdate()
        years = today.year - self.birthday.year
        if (today.month, today.day) < (self.birthday.month, self.birthday.day):
            years -= 1
        return max(years, 0)
