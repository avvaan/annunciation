"""Письма по заявкам на требы (с донорского main/service_request_services.py).

Канцелярии — сразу после подачи, просящему — подтверждение приёма и, когда
секретарь назначит день, письмо с днём и временем. Письма просящему —
на языке страницы, с которой пришла заявка; канцелярии — по-русски.
"""

from django.db import transaction
from django.utils import translation
from django.utils.formats import date_format, time_format
from django.utils.translation import gettext as _

from .mail import admin_change_url, office_recipients, send_logged
from .models import ServiceRequest


def _ru(value_callable):
    with translation.override("ru"):
        return str(value_callable())


def notify_staff_new_request(service_request, request=None):
    """Письмо канцелярии о новой заявке."""
    sr = service_request
    kind = _ru(sr.get_service_type_display)
    lines = [
        f"Треба: {kind}",
        f"Кто просит: {sr.requester_name or '—'}",
        f"E-mail: {sr.email or '—'}",
        f"Телефон: {sr.phone or '—'}",
    ]
    if sr.wants_address or sr.address:
        lines.append(f"Адрес: {sr.address or '—'}")
    if sr.wants_names or sr.names:
        lines.append(f"Имена:\n{sr.names or '—'}")
    if sr.preferred_date:
        with translation.override("ru"):
            lines.append(f"Желаемый день: {date_format(sr.preferred_date, 'l, j E Y')}")
    if sr.preferred_time_notes:
        lines.append(f"Удобное время: {sr.preferred_time_notes}")
    lines.append(f"Примечание: {sr.notes or '—'}")
    lines += ["", f"Заявка в админке: {admin_change_url(sr, request)}"]
    return send_logged(
        f"Заявка на требу: {kind}", "\n".join(lines), office_recipients(), reply_to=sr.email,
    )


def _signature():
    from core.models import SiteSettings

    return [_("С любовью о Христе,"), SiteSettings.get_solo().parish_name]


def _greeting(name):
    return _("Здравствуйте, %(name)s!") % {"name": name} if name else _("Здравствуйте!")


def _requester_confirmation(sr):
    from core.models import SiteSettings

    site = SiteSettings.get_solo()
    parts = [
        _greeting(sr.requester_name), "",
        _("Спасибо! Мы получили вашу просьбу: «%(service)s». Секретарь прихода "
          "свяжется с вами, чтобы согласовать день и время.") % {
            "service": sr.get_service_type_display()},
    ]
    if site.phone:
        parts += ["", _("Если нужно срочно — позвоните: %(phone)s.") % {"phone": site.phone}]
    parts += [""] + _signature()
    return _("Мы получили вашу просьбу о требе"), "\n".join(parts)


def send_requester_confirmation(service_request):
    if not service_request.email:
        return False
    with translation.override(service_request.language or "ru"):
        subject, body = _requester_confirmation(service_request)
    return send_logged(subject, body, [service_request.email])


def _scheduled_confirmation(sr):
    if sr.scheduled_date:
        when = date_format(sr.scheduled_date, "l, j E Y")
        if sr.scheduled_time:
            when = _("%(date)s, в %(time)s") % {
                "date": when, "time": time_format(sr.scheduled_time, "H:i")}
    else:
        when = _("день, который ещё уточнят")
    parts = [
        _greeting(sr.requester_name), "",
        _("Треба «%(service)s» назначена: %(when)s.") % {
            "service": sr.get_service_type_display(), "when": when},
    ]
    if sr.assigned_clergy:
        parts.append(_("Совершит её %(clergy)s.") % {
            "clergy": f"{sr.assigned_clergy.title} {sr.assigned_clergy.name}".strip()})
    parts += [
        "", _("Если это время вам не подходит, пожалуйста, сообщите в приход."),
        "",
    ] + _signature()
    return _("Ваша треба назначена"), "\n".join(parts)


def send_scheduled_confirmation(service_request):
    if not service_request.email:
        return False
    with translation.override(service_request.language or "ru"):
        subject, body = _scheduled_confirmation(service_request)
    return send_logged(subject, body, [service_request.email])


@transaction.atomic
def mark_scheduled(service_request, *, scheduled_date, scheduled_time=None, assigned_clergy=None):
    """Записать назначенный день и, после фиксации, написать просящему."""
    sr = ServiceRequest.objects.select_for_update().get(pk=service_request.pk)
    sr.status = ServiceRequest.Status.SCHEDULED
    sr.scheduled_date = scheduled_date
    sr.scheduled_time = scheduled_time
    if assigned_clergy is not None:
        sr.assigned_clergy = assigned_clergy
    sr.save(update_fields=[
        "status", "scheduled_date", "scheduled_time", "assigned_clergy", "updated_at",
    ])
    transaction.on_commit(lambda: send_scheduled_confirmation(sr))
    return sr


def notify_new_request(service_request, request=None):
    """Оба письма — после фиксации, чтобы откат никому не написал."""
    transaction.on_commit(lambda: notify_staff_new_request(service_request, request))
    transaction.on_commit(lambda: send_requester_confirmation(service_request))
