"""Почта раздела: кому писать в канцелярию и как отправить, ничего не сломав.

Письмо — побочный результат: записка, заявка или карточка гостя уже
сохранены, когда оно уходит. Поэтому отправка никогда не бросает
исключение наружу (как send_mail_logged у донора): сбой почтового
сервера записывается в лог, а человек видит своё «принято».
"""

import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.urls import reverse

logger = logging.getLogger(__name__)


def office_recipients():
    """Канцелярия: OFFICE_EMAIL, а без него — e-mail прихода из админки."""
    address = getattr(settings, "OFFICE_EMAIL", "") or ""
    if not address:
        from core.models import SiteSettings

        address = SiteSettings.get_solo().email or ""
    return [address] if address else []


def send_logged(subject, body, recipients, *, reply_to=None):
    """Отправить письмо; вернуть True, если почтовый сервер его принял."""
    recipients = [address for address in recipients if address]
    if not recipients:
        return False
    try:
        EmailMessage(
            subject=subject,
            body=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            reply_to=[reply_to] if reply_to else None,
        ).send()
    except Exception:  # noqa: BLE001 — любой сбой почты не должен ронять запрос
        logger.exception("Could not send %r to %s", subject, ", ".join(recipients))
        return False
    return True


def absolute_url(path, request=None):
    """Полный адрес для ссылки в письме: SITE_URL, иначе адрес запроса."""
    base = getattr(settings, "SITE_URL", "") or ""
    if base:
        return f"{base.rstrip('/')}{path}"
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def admin_change_url(obj, request=None):
    """Ссылка на запись в админке — секретарю не нужно её искать."""
    opts = obj._meta
    path = reverse(f"admin:{opts.app_label}_{opts.model_name}_change", args=[obj.pk])
    return absolute_url(path, request)
