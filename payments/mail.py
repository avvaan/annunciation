"""Mail for online giving: the office's address, and sending that never raises.

Every message here is about something already done — a gift Square has
accepted, a pledge saved, an order paid — so a mail failure must be logged,
never turned into an error on the page (or a rollback of the record).
"""
import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def site_settings():
    from core.models import SiteSettings

    return SiteSettings.get_solo()


def office_email():
    """Where the office's notifications go: OFFICE_EMAIL, else the parish
    e-mail in the admin (SiteSettings)."""
    return getattr(settings, "OFFICE_EMAIL", "") or site_settings().email


def absolute_url(path, request=None):
    """An absolute link for an e-mail: SITE_URL when set, else the request's
    own host."""
    base = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    if base:
        return base + path
    if request is not None:
        return request.build_absolute_uri(path)
    return path


def send_mail_logged(*, subject, message, recipient_list):
    """Sends one message. Returns True when it went out; never raises."""
    recipients = [address for address in recipient_list if address]
    if not recipients:
        return False
    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=recipients,
            fail_silently=False,
        )
    except Exception:
        logger.exception("Notification e-mail failed — subject %r, recipients %s",
                         subject, ", ".join(recipients))
        return False
    return True


def notify_office(*, subject, message):
    return send_mail_logged(subject=subject, message=message,
                            recipient_list=[office_email()])
