"""E-mail notifications for the parish council portal.

Plain-text letters in Russian. Every helper here is fire-and-forget: a mail
server that is down must never break the page that triggered the letter, so
failures are logged and swallowed (``send_group_email`` is the one exception:
the mailing page reports its failure to the sender).
"""

import logging

from django.conf import settings
from django.core.mail import EmailMessage
from django.urls import reverse
from django.utils import formats, translation

logger = logging.getLogger(__name__)


# ── plumbing ──────────────────────────────────────────────────────────────────

def site_url(request=None):
    """The site's own address, for links in letters: ``SITE_URL`` first, else
    the address the current request came in on, else nothing (relative)."""
    base = (getattr(settings, 'SITE_URL', '') or '').rstrip('/')
    if base:
        return base
    if request is not None:
        return request.build_absolute_uri('/').rstrip('/')
    return ''


def parish_name():
    try:
        from core.models import SiteSettings
        return SiteSettings.get_solo().parish_name
    except Exception:  # noqa: BLE001 — a letter must not fail for want of a name
        return ''


def office_email():
    """Where office notifications go: ``OFFICE_EMAIL``, else SiteSettings.email."""
    address = getattr(settings, 'OFFICE_EMAIL', '') or ''
    if address:
        return address
    try:
        from core.models import SiteSettings
        return SiteSettings.get_solo().email or ''
    except Exception:  # noqa: BLE001
        return ''


def _signature():
    name = parish_name()
    return f'Во Христе,\n{name}' if name else 'Во Христе'


def _name(user):
    return user.get_full_name() or user.get_username()


def _day(value, with_weekday=True):
    """A date in Russian: «воскресенье, 12 октября 2026»."""
    with translation.override('ru'):
        return formats.date_format(value, 'l, j E Y' if with_weekday else 'j E Y')


def send_group_email(subject, body, recipients, reply_to=None, attachments=None):
    """Send one e-mail to a group, hidden from each other via BCC.

    ``attachments`` is a list of (filename, content_bytes, mimetype) tuples.
    Returns the number of recipients addressed. Raises on failure so the
    caller can report it.
    """
    recipients = sorted({r for r in recipients if r})
    if not recipients:
        return 0
    msg = EmailMessage(
        subject=subject,
        body=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[settings.DEFAULT_FROM_EMAIL],  # visible To; real recipients are BCC'd
        bcc=recipients,
        reply_to=[r for r in (reply_to or []) if r] or None,
    )
    for name, content, mimetype in (attachments or []):
        msg.attach(name, content, mimetype)
    msg.send(fail_silently=False)
    return len(recipients)


def _safe_send(subject, message, recipients, reply_to=None):
    recipients = [r for r in recipients if r]
    if not recipients:
        return False
    try:
        EmailMessage(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            reply_to=[r for r in (reply_to or []) if r] or None,
        ).send(fail_silently=False)
    except Exception:  # noqa: BLE001 — never let e-mail break the request flow
        logger.exception('Council portal e-mail failed: %s', subject)
        return False
    return True


# ── access requests ───────────────────────────────────────────────────────────

def notify_office_new_request(membership_request, base=''):
    """Tell the office someone asked for portal access."""
    user = membership_request.user
    approvals_url = base + reverse('council:approvals')
    message = (
        'Новая заявка на доступ к порталу совета.\n\n'
        f'Имя:      {_name(user)}\n'
        f'E-mail:   {user.email or "—"}\n'
        f'Телефон:  {membership_request.phone or "—"}\n'
        f'Связь с приходом: {membership_request.parish_connection or "—"}\n'
        f'Примечание: {membership_request.note or "—"}\n\n'
        f'Рассмотреть заявку:\n{approvals_url}\n'
    )
    return _safe_send('Портал совета — новая заявка на доступ', message, [office_email()])


def notify_user_approved(membership_request, base=''):
    """Tell the parishioner their access was approved."""
    user = membership_request.user
    if not user.email:
        return False
    portal_url = base + reverse('council:dashboard')
    tier = (
        'как члену приходского совета' if membership_request.is_council_member
        else 'как прихожанину'
    )
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        f'Вам открыт доступ к порталу прихода {tier}.\n'
        f'Войти можно здесь:\n{portal_url}\n\n'
        f'{_signature()}'
    )
    return _safe_send('Доступ к порталу прихода открыт', message, [user.email])


def notify_user_declined(membership_request, base=''):
    """Tell the person their request was not approved (kindly, briefly)."""
    user = membership_request.user
    if not user.email:
        return False
    contact = office_email()
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        'К сожалению, ваша заявка на доступ к порталу прихода пока не одобрена.\n'
        + (f'Если это ошибка, напишите нам: {contact}\n\n' if contact else '\n')
        + _signature()
    )
    return _safe_send('Заявка на доступ к порталу прихода', message, [user.email])


def notify_user_access_granted(user, base=''):
    """Tell a user (given access directly in the admin) that they can sign in."""
    if not user.email:
        return False
    portal_url = base + reverse('council:dashboard')
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        'Вам открыт доступ к порталу приходского совета.\n'
        f'Войти можно здесь:\n{portal_url}\n\n'
        f'{_signature()}'
    )
    return _safe_send('Доступ к порталу совета открыт', message, [user.email])


# ── reminders ─────────────────────────────────────────────────────────────────

def _lead_phrase(days_until):
    if days_until < 0:
        return f'прошло {abs(days_until)} дн. назад'
    if days_until == 0:
        return 'состоится сегодня'
    if days_until == 1:
        return 'состоится завтра'
    return f'состоится через {days_until} дн.'


def send_meeting_reminder(meeting, user, days_until, base=''):
    when = _day(meeting.date)
    if meeting.time:
        when += f' в {meeting.time:%H:%M}'
    url = base + reverse('council:meeting_detail', args=[meeting.pk])
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        f'Напоминаем: заседание приходского совета «{meeting.title}» '
        f'{_lead_phrase(days_until)}.\n\n'
        f'Когда: {when}\n'
        f'Где:   {meeting.location or "—"}\n\n'
        f'Повестка и подробности:\n{url}\n\n'
        f'{_signature()}'
    )
    return _safe_send(f'Напоминание о заседании совета — {meeting.title}', message, [user.email])


def send_task_reminder(item, user, days_until, base=''):
    due = _day(item.due_date) if item.due_date else '—'
    phrase = (
        'просрочено' if days_until < 0 else
        'нужно выполнить сегодня' if days_until == 0 else
        'нужно выполнить завтра' if days_until == 1 else
        f'нужно выполнить через {days_until} дн.'
    )
    url = base + reverse('council:task_list')
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        f'Напоминаем: поручение «{item.title}» {phrase}.\n\n'
        f'Срок: {due}\n'
        f'{item.description}\n\n'
        f'Ваши поручения:\n{url}\n\n'
        f'{_signature()}'
    )
    return _safe_send(f'Напоминание о поручении — {item.title}', message, [user.email])


def notify_task_assigned(item, assigned_by=None, base=''):
    user = item.assignee
    if not user or not user.email:
        return False
    due = _day(item.due_date) if item.due_date else '—'
    who = _name(assigned_by) if assigned_by else (parish_name() or 'Приходской совет')
    where = f'в служении «{item.ministry.name}»' if item.ministry_id else 'в приходском совете'
    url = base + reverse('council:task_list')
    message = (
        f'Здравствуйте, {_name(user)}!\n\n'
        f'{who} поручил(а) вам задачу {where}.\n\n'
        f'Задача: {item.title}\n'
        f'Срок:   {due}\n'
        f'Подробности: {item.description or "—"}\n\n'
        f'Ваши открытые поручения:\n{url}\n\n'
        f'{_signature()}'
    )
    return _safe_send(f'Новое поручение — {item.title}', message, [user.email])
