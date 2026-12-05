"""Пожертвования к запискам, оплачиваемые онлайн, — стык с оплатой.

Как это устроено (как у донора): на странице записок карточное поле
Square Web Payments SDK (и Apple Pay, где он доступен) превращает карту в
одноразовый токен; скрипт шлёт его вместе с именами JSON-ом на
/donate/pay/ — вьюху оплаты участка payments, перенесённую с донорской
`square_payment`. Номер карты на наш сервер не попадает.

Записку создаёт не форма, а оплата: человек вписал имена, выбрал сумму и
нажал «Пожертвовать» — после того как Square принял платёж, записка
сохраняется с отметкой о пожертвовании. Без Square блок оплаты не
показывается, и имена подаются обычной кнопкой, как прежде.

Контракт для /donate/pay/ (участок payments), JSON как у донора:

    source_id, amount (доллары), frequency="one-time", purpose,
    requester_name, requester_email, requester_phone,
    living_names, departed_names, notes,
    sorocoust_living_names, sorocoust_departed_names  (для purpose=sorocoust_40),
    commemoration_submission_id  (записка, только что поданная в этой сессии),
    kind ("liturgy" | "sorokoust"), offering_id  (строка прайса Offering).

    from commemorations import offerings
    if offerings.is_offering_purpose(purpose):
        error = offerings.check_offering(request, data, purpose=purpose,
                                         amount_cents=amount_cents)
        if error:                                    # до списания денег
            return JsonResponse({"success": False, "error": error}, status=400)
    ... списать через Square ...
    if ok and offerings.is_offering_purpose(purpose):
        note = offerings.record_offering(request, data, purpose=purpose,
                                         amount_cents=amount_cents,
                                         payment_id=payment_id)

Для назначений из FIXED_PRICE_PURPOSES свою проверку минимальной суммы
(DONATION_MIN_AMOUNT) вьюха оплаты пропускает: цену держит check_offering.
"""

import logging
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.urls import NoReverseMatch, reverse
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from .dates import next_liturgy_date
from .forms import OfferingNoteForm, normalize_name_lines
from .models import Commemoration, NoteOffering, Offering, money, sorokoust_end

logger = logging.getLogger(__name__)

Purpose = Offering.Purpose
OFFERING_PURPOSES = tuple(Purpose.values)          # commemoration, prosphora, sorocoust_40
FIXED_PRICE_PURPOSES = (Purpose.PROSPHORA, Purpose.SOROCOUST)
SESSION_KEY = "last_commemoration"                 # тот же ключ, что у формы записки

# Вьюха оплаты переносится параллельно; пока её нет, адрес известен по
# контракту. Как только появится маршрут с одним из этих имён — берём его.
PAY_URL_NAMES = ("payments:square_payment", "payments:pay", "square_payment")
DEFAULT_PAY_URL = "/donate/pay/"


def is_offering_purpose(purpose):
    return purpose in OFFERING_PURPOSES


def min_amount():
    """Наименьшее пожертвование «на выбор», в долларах. Защита от проверки
    краденых карт копеечными платежами (DONATION_MIN_AMOUNT у донора)."""
    try:
        value = int(getattr(settings, "DONATION_MIN_AMOUNT", 5))
    except (TypeError, ValueError):
        value = 5
    return max(value, 1)


# ── что показать на странице ────────────────────────────────────────────────

def square_config():
    app_id = getattr(settings, "SQUARE_APPLICATION_ID", "") or ""
    location_id = getattr(settings, "SQUARE_LOCATION_ID", "") or ""
    environment = getattr(settings, "SQUARE_ENVIRONMENT", "") or "production"
    return {
        "enabled": bool(app_id and location_id),
        "app_id": app_id,
        "location_id": location_id,
        "sandbox": environment == "sandbox",
    }


def pay_url():
    for name in PAY_URL_NAMES:
        try:
            return reverse(name)
        except NoReverseMatch:
            continue
    return DEFAULT_PAY_URL


def page_context(note=None):
    """Всё, что нужно шаблону для блока пожертвования.

    `note` — уже поданная записка (страница подтверждения): тогда суммы
    подбираются под её вид, а оплата прикрепится к ней.
    """
    square = square_config()
    if not square["enabled"]:
        return {"offering": None}

    minimum = min_amount()
    rows = list(Offering.objects.filter(is_active=True))
    suggested = [o for o in rows if o.purpose == Purpose.COMMEMORATION and o.amount >= minimum]
    fixed = [o for o in rows if o.purpose == Purpose.PROSPHORA]
    sorokoust = [o for o in rows if o.purpose == Purpose.SOROCOUST]

    # Какие суммы видны при каком виде записки. Сорокоуст с назначенной
    # ценой — только эта цена; без неё — те же суммы, что у обедни.
    general_kinds = "liturgy" if sorokoust else "liturgy sorokoust"
    chips = (
        [_chip(o, general_kinds) for o in suggested]
        + [_chip(o, general_kinds) for o in fixed]
        + [_chip(o, "sorokoust") for o in sorokoust]
    )
    chips.append({
        "other": True, "amount": "", "purpose": Purpose.COMMEMORATION,
        "offering_id": "", "kinds": general_kinds, "max_names": "",
        "title": "",
    })
    if note is not None:
        kind = Commemoration.Kind.SOROKOUST if note.is_sorokoust else Commemoration.Kind.LITURGY
        chips = [c for c in chips if kind in c["kinds"].split()]

    from core.models import SiteSettings

    return {"offering": {
        "square": square,
        "chips": chips,
        "min_amount": minimum,
        "config": {
            "appId": square["app_id"],
            "locationId": square["location_id"],
            "payUrl": pay_url(),
            "minAmount": minimum,
            "fixedPurposes": list(FIXED_PRICE_PURPOSES),
            "walletLabel": SiteSettings.get_solo().parish_name,
            "noteId": note.pk if note is not None else "",
            "acceptedUrl": reverse("commemorations:accepted_latest"),
            "language": get_language() or "ru",
            "messages": _client_messages(minimum),
        },
    }}


def _chip(offering, kinds):
    return {
        "other": False,
        "amount": money(offering.amount),
        "purpose": offering.purpose,
        "offering_id": offering.pk,
        "kinds": kinds,
        "max_names": offering.max_names or "",
        "title": offering.title if offering.is_fixed_price else "",
    }


def _client_messages(minimum):
    return {
        "minAmount": _("Сумма пожертвования — не меньше $%(min)s.") % {"min": minimum},
        "noNames": _("Впишите имена, прежде чем жертвовать."),
        "tooManyNames": _("За это пожертвование можно вписать не больше %(limit)s имён в каждый список."),
        "noContact": _("Оставьте e-mail или телефон — на случай если нужно будет уточнить имена."),
        "cardFailed": _("Не удалось загрузить поле для карты. Обновите страницу или подайте записку без пожертвования."),
        "cardCheck": _("Проверьте данные карты и попробуйте ещё раз."),
        "applePayFailed": _("Apple Pay не смог провести платёж. Попробуйте ещё раз или оплатите картой."),
        "declined": _("Платёж не прошёл. Попробуйте ещё раз."),
        "generic": _("Что-то пошло не так. Попробуйте ещё раз."),
        "processing": _("Проводим платёж…"),
        "button": _("Пожертвовать $%(amount)s"),
        "thanksTitle": _("Спасибо за пожертвование"),
        "thanksBody": _("Пожертвование получено. Спаси Господи!"),
    }


# ── проверка до оплаты и запись после ───────────────────────────────────────

def _offering_for(purpose, amount_cents, offering_id=None):
    """Строка прайса, по которой идёт платёж: названная скриптом или,
    если её нет, единственная подходящая по сумме."""
    rows = Offering.objects.filter(is_active=True, purpose=purpose)
    if offering_id:
        try:
            found = rows.filter(pk=int(offering_id)).first()
        except (TypeError, ValueError):
            found = None
        if found is not None:
            return found
    for row in rows:
        if int(round(row.amount * 100)) == amount_cents:
            return row
    return None


def _session_note(request, data):
    """Записка, к которой прикрепить пожертвование, — только та, что подана
    в этой же сессии. Номер из запроса без сессии ничего не открывает:
    иначе перебором можно было бы дописываться к чужим запискам."""
    wanted = data.get("commemoration_submission_id")
    session = getattr(request, "session", None)
    if not wanted or session is None:
        return None
    try:
        wanted = int(wanted)
    except (TypeError, ValueError):
        return None
    if session.get(SESSION_KEY) != wanted:
        return None
    return Commemoration.objects.filter(pk=wanted).first()


def _note_form(data, purpose, max_names=None):
    """Форма записки из JSON оплаты — с той же проверкой, что на сайте."""
    if purpose == Purpose.SOROCOUST:
        living = data.get("sorocoust_living_names") or data.get("living_names") or ""
        departed = data.get("sorocoust_departed_names") or data.get("departed_names") or ""
        kind = Commemoration.Kind.SOROKOUST
    else:
        living = data.get("living_names") or ""
        departed = data.get("departed_names") or ""
        kind = data.get("kind") if data.get("kind") in Commemoration.Kind.values else \
            Commemoration.Kind.LITURGY
    return OfferingNoteForm({
        "kind": kind,
        "requester_name": (data.get("requester_name") or "").strip(),
        "email": (data.get("requester_email") or data.get("email") or "").strip(),
        "phone": (data.get("requester_phone") or "").strip(),
        "living_names": living,
        "departed_names": departed,
        "notes": (data.get("notes") or "").strip(),
    }, max_names=max_names)


def _first_error(form):
    for errors in form.errors.values():
        if errors:
            return str(errors[0])
    return _("Не удалось принять записку.")


def check_offering(request, data, *, purpose, amount_cents):
    """До списания денег: '' — можно платить, иначе — что сказать человеку.

    Проверяет цену (твёрдую — по прайсу, «на выбор» — по минимуму) и
    записку: те же правила имён и контактов, что у формы на сайте.
    """
    if not is_offering_purpose(purpose):
        return _("Неизвестное назначение пожертвования.")

    offering = None
    if purpose in FIXED_PRICE_PURPOSES:
        offering = _offering_for(purpose, amount_cents, data.get("offering_id"))
        if offering is None:
            prices = Offering.objects.filter(is_active=True, purpose=purpose)
            if not prices.exists():
                return _("Онлайн это пожертвование пока не принимается.")
            listed = ", ".join(f"{o.title} — ${money(o.amount)}" for o in prices)
            return _("Пожертвование с твёрдой ценой: %(prices)s.") % {"prices": listed}
        if int(round(offering.amount * 100)) != amount_cents:
            return _("Пожертвование «%(title)s» — $%(amount)s.") % {
                "title": offering.title, "amount": money(offering.amount)}
    elif amount_cents < min_amount() * 100:
        return _("Сумма пожертвования — не меньше $%(min)s.") % {"min": min_amount()}

    note = _session_note(request, data)
    if note is not None:
        if purpose == Purpose.SOROCOUST and not note.is_sorokoust:
            return _("Эта записка подана не как сорокоуст.")
        return ""

    form = _note_form(data, purpose, max_names=offering.max_names if offering else None)
    if not form.is_valid():
        return _first_error(form)
    return ""


def record_offering(request, data, *, purpose, amount_cents, payment_id=""):
    """После того как Square принял платёж: записка и пожертвование.

    Прикрепляет пожертвование к записке, поданной в этой сессии, или
    создаёт записку из имён в запросе. Деньги уже списаны, поэтому имена
    сохраняются, даже если что-то в них не прошло бы проверку (вьюха
    оплаты должна была позвать check_offering), — секретарь разберётся,
    а имена не пропадут. Письмо канцелярии уходит после фиксации.
    Возвращает записку.
    """
    amount = (Decimal(amount_cents) / 100).quantize(Decimal("0.01"))
    offering = _offering_for(purpose, amount_cents, data.get("offering_id"))

    with transaction.atomic():
        note = _session_note(request, data)
        created = note is None
        if created:
            form = _note_form(data, purpose)
            form.is_valid()
            cleaned = getattr(form, "cleaned_data", {})
            raw = form.data
            kind = raw["kind"]
            note = Commemoration(
                kind=kind,
                requester_name=cleaned.get("requester_name", raw["requester_name"])[:200],
                email=cleaned.get("email") or raw["email"][:254],
                phone=raw["phone"][:30],
                living_names=cleaned.get("living_names") or normalize_name_lines(raw["living_names"]),
                departed_names=cleaned.get("departed_names") or normalize_name_lines(raw["departed_names"]),
                notes=raw["notes"],
                language=get_language() or "",
            )
            if kind == Commemoration.Kind.SOROKOUST:
                note.first_service_date = next_liturgy_date()
                note.last_service_date = sorokoust_end(
                    note.first_service_date, Commemoration.SOROKOUST_LITURGIES
                )
            note.save()
        NoteOffering.objects.create(
            note=note,
            purpose=purpose,
            title=offering.title if offering and offering.is_fixed_price else "",
            amount=amount,
            payment_id=(payment_id or "")[:64],
        )

    session = getattr(request, "session", None)
    if session is not None:
        session[SESSION_KEY] = note.pk

    if created:
        from .services import notify_commemoration

        transaction.on_commit(
            lambda: notify_commemoration(note, source="с пожертвованием онлайн", request=request)
        )
    return note
