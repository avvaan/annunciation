"""Записки после подачи: письмо в канцелярию, сбор пачки, отметка печати
и письма подавшим «ваши имена помянуты».

Перенесено с донора (main/commemoration_services.py и
main.views.notify_commemoration) и приведено к здешней модели: одна
записка с счётчиком литургий вместо двух классов, связь с пачками —
«многие ко многим».
"""

import logging

from django.db import transaction
from django.utils import timezone, translation
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from .mail import admin_change_url, office_recipients, send_logged
from .models import Commemoration, CommemorationBatch, money

logger = logging.getLogger(__name__)


def _ru_date(value):
    with translation.override("ru"):
        return date_format(value, "j E Y")


# ── письмо в канцелярию ─────────────────────────────────────────────────────

def notify_commemoration(note, source="", request=None):
    """Письмо канцелярии с именами только что поданной записки.

    Публичная точка входа: её зовут и форма на сайте, и оплата записки
    онлайн (commemorations.offerings.record_offering), и может позвать
    любой другой участок, принимающий записки (например, будущее
    приложение). `source` дописывается в тему письма: «(оплачено онлайн)».

    Письмо — на русском: канцелярия читает по-русски, на каком бы языке ни
    была страница. Ответ на письмо уходит подавшему (Reply-To).
    """
    lines = [
        f"Вид: {_kind_ru(note)}",
        f"Подал(а): {note.requester_name or '—'}",
        f"E-mail: {note.email or '—'}",
        f"Телефон: {note.phone or '—'}",
    ]
    if note.is_sorokoust and note.first_service_date:
        span = f"Сорокоуст: с {_ru_date(note.first_service_date)}"
        if note.last_service_date:
            span += f" по {_ru_date(note.last_service_date)}"
        lines.append(span)
    offerings = list(note.offerings.all()) if note.pk else []
    for offering in offerings:
        lines.append(f"Пожертвование: {offering.label} — ${money(offering.amount)}")
    lines += [
        "",
        f"О здравии ({len(note.living_list)}):",
        note.living_names or "—",
        "",
        f"О упокоении ({len(note.departed_list)}):",
        note.departed_names or "—",
    ]
    if note.notes:
        lines += ["", f"Примечание: {note.notes}"]
    lines += ["", f"Записка в админке: {admin_change_url(note, request)}"]

    subject = "Новая записка о поминовении"
    if source:
        subject += f" ({source})"
    return send_logged(subject, "\n".join(lines), office_recipients(), reply_to=note.email)


def _kind_ru(note):
    with translation.override("ru"):
        return str(note.get_kind_display())


# ── сбор пачки ──────────────────────────────────────────────────────────────

def active_sorokousts():
    """Все сорокоусты, которым ещё осталось литургий."""
    return [
        note for note in Commemoration.objects.filter(
            total_liturgies__gt=1, completed_at__isnull=True,
        ).order_by("submitted_at", "pk")
        if note.is_active
    ]


@transaction.atomic
def collect_batch(notes, *, service_date=None, title=""):
    """Собрать пачку из записок и всех действующих сорокоустов.

    Сорокоусты попадают в КАЖДУЮ пачку, даже если секретарь их не выбрала:
    у донора сорокоуст, не попавший в выбор, неделями стоял на «40 из 40».
    Возвращает пачку или None, если печатать нечего.
    """
    service_date = service_date or timezone.localdate()
    chosen = {note.pk: note for note in notes if note.is_active}
    for note in active_sorokousts():
        chosen.setdefault(note.pk, note)
    if not chosen:
        return None

    batch = CommemorationBatch.objects.create(
        title=title or f"Записки к {service_date:%d.%m.%Y}",
        service_date=service_date,
    )
    now = timezone.now()
    for note in chosen.values():
        note.status = Commemoration.Status.BATCHED
        note.batched_at = now
        note.save(update_fields=["status", "batched_at"])
    batch.notes.add(*chosen.values())
    return batch


def release_batch(batch, error):
    """PDF не получился: записки — обратно в очередь, пачка — с ошибкой.

    Связи с пачкой снимаем: пустая неудачная пачка честнее, чем «пачка»
    с записками, которые никто не печатал. Следующий сбор возьмёт их снова.
    """
    with transaction.atomic():
        for note in batch.notes.all():
            note.status = Commemoration.Status.PENDING
            note.batched_at = None
            note.save(update_fields=["status", "batched_at"])
        batch.notes.clear()
        batch.status = CommemorationBatch.Status.FAILED
        batch.error_message = str(error)
        batch.save(update_fields=["status", "error_message"])


# ── отметка печати ──────────────────────────────────────────────────────────

@transaction.atomic
def mark_batch_printed(batch, *, printed_at=None, printer_name=None, print_job_id=None):
    """Пачка напечатана: сдвинуть счётчики записок и написать подавшим.

    Идемпотентно: повторный вызов для уже напечатанной пачки ничего не
    меняет — ни счётчик сорокоуста, ни письма не удваиваются. Через эту
    функцию идут все пути печати: действие в админке и команда
    process_commemoration_notes --print.
    """
    printed_at = printed_at or timezone.now()
    batch = CommemorationBatch.objects.select_for_update().get(pk=batch.pk)
    if batch.status == CommemorationBatch.Status.PRINTED and batch.printed_at:
        return batch

    update_fields = ["status", "printed_at"]
    batch.status = CommemorationBatch.Status.PRINTED
    batch.printed_at = printed_at
    if printer_name is not None:
        batch.printer_name = printer_name
        update_fields.append("printer_name")
    if print_job_id is not None:
        batch.print_job_id = print_job_id
        update_fields.append("print_job_id")
    batch.save(update_fields=update_fields)

    recipients = []
    for note in batch.notes.select_for_update().order_by("submitted_at", "pk"):
        if not note.is_active:
            continue
        if note.first_service_date is None and batch.service_date:
            note.first_service_date = batch.service_date
        note.mark_printed(when=printed_at)
        recipients.append({
            "email": (note.email or "").strip(),
            "name": note.requester_name or "",
            "language": note.language,
            "living": note.living_list,
            "departed": note.departed_list,
            "sorokoust": note.is_sorokoust,
            "printed": note.printed_count,
            "total": note.total_liturgies,
            "remaining": note.remaining_liturgies,
        })

    # Письма — только после фиксации: откат печати не должен никого
    # обрадовать, а задержка почты — держать блокировки в базе.
    service_date = batch.service_date
    transaction.on_commit(lambda: _send_names_read(recipients, service_date))
    return batch


def _send_names_read(recipients, service_date):
    from core.models import SiteSettings

    site = SiteSettings.get_solo()
    for item in recipients:
        if not item["email"]:
            continue
        with translation.override(item["language"] or "ru"):
            subject, body = _names_read_message(item, service_date, site)
        send_logged(subject, body, [item["email"]])


def _names_read_message(item, service_date, site):
    upcoming = bool(service_date and service_date > timezone.localdate())
    greeting = (
        _("Здравствуйте, %(name)s!") % {"name": item["name"]}
        if item["name"] else _("Здравствуйте!")
    )
    parish = site.parish_name
    if upcoming:
        subject = _("Ваша записка передана в алтарь")
        lead = _("Имена, которые вы подали, переданы в алтарь (%(parish)s) и будут помянуты "
                 "на Божественной литургии %(date)s.") % {
            "parish": parish, "date": date_format(service_date, "j E Y")}
    else:
        subject = _("Ваши имена помянуты на Божественной литургии")
        lead = _("Имена, которые вы подали, помянуты в алтаре (%(parish)s).") % {"parish": parish}
    parts = [
        greeting, "", lead, "",
        _("На проскомидии — приготовлении Святых Даров перед литургией — за каждое "
          "имя вынимается частица из просфоры, и ваши близкие поминаются у жертвенника."),
    ]
    if item["living"]:
        parts += ["", _("О здравии:")] + [f"  {name}" for name in item["living"]]
    if item["departed"]:
        parts += ["", _("О упокоении:")] + [f"  {name}" for name in item["departed"]]
    if item["sorokoust"]:
        if item["remaining"] > 0:
            extra = _("Это литургия %(done)d из %(total)d вашего сорокоуста; "
                      "осталось %(left)d.") % {
                "done": item["printed"], "total": item["total"], "left": item["remaining"]}
        else:
            extra = _("Этой литургией ваш сорокоуст завершается: имена помянуты "
                      "на всех %(total)d литургиях.") % {"total": item["total"]}
        parts += ["", extra]
    parts += [
        "",
        _("Да помянет их Господь Бог во Царствии Своем."),
        "",
        _("С любовью о Христе,"),
        parish,
    ]
    return subject, "\n".join(parts)
