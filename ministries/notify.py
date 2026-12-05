"""E-mail from the ministries portal.

Every helper here is fire-and-forget: a mail server that is down must never
break the page that triggered the message, so ``_safe_send`` logs and moves on.

Messages are written in the site's language (Russian) through gettext, so the
English catalogue carries their translations. Links are absolute, built from
``settings.SITE_URL`` or, failing that, from the request.
"""

import logging
from typing import NamedTuple

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMessage
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)


# ── Plumbing ────────────────────────────────────────────────────────────────

def site_url(request=None):
    base = (getattr(settings, "SITE_URL", "") or "").rstrip("/")
    if base:
        return base
    if request is not None:
        return request.build_absolute_uri("/").rstrip("/")
    return ""


def absolute(path, request=None, base=None):
    return f"{base if base is not None else site_url(request)}{path}"


def _parish_name():
    from core.models import SiteSettings

    try:
        return SiteSettings.get_solo().parish_name
    except Exception:  # noqa: BLE001 — never let a lookup break a notification
        return ""


def office_email():
    """Where office notifications go: OFFICE_EMAIL, else SiteSettings.email."""
    address = (getattr(settings, "OFFICE_EMAIL", "") or "").strip()
    if address:
        return address
    from core.models import SiteSettings

    try:
        return (SiteSettings.get_solo().email or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _safe_send(subject, message, recipients, reply_to=None):
    """Send one message; ``reply_to`` makes a plain Reply reach that list."""
    recipients = sorted({r.strip() for r in recipients if r and r.strip()})
    if not recipients:
        return 0
    try:
        EmailMessage(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            reply_to=[r for r in (reply_to or []) if r] or None,
        ).send(fail_silently=False)
    except Exception:  # noqa: BLE001 — never let email break the request flow
        logger.exception("Ministries portal email failed: %s", subject)
        return 0
    return len(recipients)


def _name(user):
    if user is None:
        return _("Кто-то")
    return (user.get_full_name() or user.username).strip()


def _signature():
    parish = _parish_name()
    return _("Во Христе,\n{parish}").format(parish=parish) if parish else _("Во Христе")


def _in_site_language(func):
    """Write the message in the site's language whatever the request used."""

    def wrapped(*args, **kwargs):
        with translation.override(settings.LANGUAGE_CODE):
            return func(*args, **kwargs)

    wrapped.__name__ = func.__name__
    wrapped.__doc__ = func.__doc__
    return wrapped


# ── Who gets ministry mail ──────────────────────────────────────────────────

def ministry_leader_emails(ministry):
    """Addresses of everyone who leads a ministry (M2M plus leader memberships)."""
    from .models import MinistryMembership

    emails = set(ministry.leaders.filter(is_active=True).exclude(email="")
                 .values_list("email", flat=True))
    emails.update(
        ministry.memberships.filter(
            role=MinistryMembership.Role.LEADER, status=MinistryMembership.Status.ACTIVE,
            user__is_active=True,
        ).exclude(user__email="").values_list("user__email", flat=True)
    )
    return sorted(emails)


def broadcast_emails(ministry, leaders_only=False, exclude_user=None, include_mine_ids=None):
    """Members (and leaders) who want this message, by their NotificationSetting.

    - ``off``  never;
    - ``mine`` only if their id is in ``include_mine_ids`` (a thread they are in);
    - ``all``  always — also the default when no setting exists.
    """
    from .models import MinistryMembership, NotificationSetting

    ids = set(ministry.leaders.values_list("id", flat=True))
    leader_rows = ministry.memberships.filter(status=MinistryMembership.Status.ACTIVE)
    if leaders_only:
        leader_rows = leader_rows.filter(role=MinistryMembership.Role.LEADER)
    ids.update(leader_rows.values_list("user_id", flat=True))
    if exclude_user is not None:
        ids.discard(exclude_user.pk)

    levels = dict(NotificationSetting.objects.filter(user_id__in=ids)
                  .values_list("user_id", "ministry_level"))
    mine = include_mine_ids or set()
    emails = []
    for user in get_user_model().objects.filter(id__in=ids, is_active=True).exclude(email=""):
        level = levels.get(user.id, NotificationSetting.LEVEL_ALL)
        if level == NotificationSetting.LEVEL_OFF:
            continue
        if level == NotificationSetting.LEVEL_MINE and user.id not in mine:
            continue
        emails.append(user.email)
    return emails


# ── Ministry notifications ──────────────────────────────────────────────────

@_in_site_language
def notify_join_request(membership, request=None):
    ministry, user = membership.ministry, membership.user
    url = absolute(reverse("ministries:ministry_members", args=[ministry.slug]), request)
    message = _(
        "{who} просит принять его (её) в служение «{ministry}».\n\n"
        "E-mail: {email}\nСообщение: {note}\n\n"
        "Принять или отклонить заявку можно здесь:\n{url}\n"
    ).format(who=_name(user), ministry=ministry.name, email=user.email or "—",
             note=membership.message or "—", url=url)
    return _safe_send(_("Заявка в служение — {ministry}").format(ministry=ministry.name),
                      message, ministry_leader_emails(ministry))


@_in_site_language
def notify_new_topic(topic, request=None):
    ministry = topic.ministry
    url = absolute(reverse("ministries:topic_detail", args=[topic.pk]), request)
    message = _(
        "{who} начал(а) обсуждение «{title}» в служении «{ministry}».\n\n"
        "{body}\n\nЧитать и отвечать:\n{url}\n"
    ).format(who=_name(topic.author), title=topic.title, ministry=ministry.name,
             body=topic.body, url=url)
    return _safe_send(_("Новая тема — {ministry}").format(ministry=ministry.name), message,
                      broadcast_emails(ministry, exclude_user=topic.author))


@_in_site_language
def notify_new_comment(comment, request=None):
    topic = comment.topic
    ministry = topic.ministry
    url = absolute(reverse("ministries:topic_detail", args=[topic.pk]), request)
    # People on the "mine" level still hear about threads they take part in.
    participants = set(topic.comments.exclude(author=None).values_list("author_id", flat=True))
    if topic.author_id:
        participants.add(topic.author_id)
    message = _(
        "{who} ответил(а) в обсуждении «{title}» ({ministry}).\n\n"
        "{body}\n\nЧитать и отвечать:\n{url}\n"
    ).format(who=_name(comment.author), title=topic.title, ministry=ministry.name,
             body=comment.body, url=url)
    return _safe_send(
        _("Новый ответ — {title}").format(title=topic.title), message,
        broadcast_emails(ministry, exclude_user=comment.author, include_mine_ids=participants),
    )


@_in_site_language
def notify_new_member(membership, request=None):
    ministry = membership.ministry
    url = absolute(reverse("ministries:ministry_detail", args=[ministry.slug]), request)
    message = _(
        "{who} теперь в служении «{ministry}».\n\nСтраница служения:\n{url}\n"
    ).format(who=_name(membership.user), ministry=ministry.name, url=url)
    return _safe_send(_("Новый участник — {ministry}").format(ministry=ministry.name), message,
                      broadcast_emails(ministry, exclude_user=membership.user))


@_in_site_language
def notify_new_document(document, request=None):
    ministry = document.ministry
    url = absolute(reverse("ministries:ministry_detail", args=[ministry.slug]), request)
    message = _(
        "В служении «{ministry}» новый документ: «{title}».\n\nПосмотреть:\n{url}\n"
    ).format(ministry=ministry.name, title=document.title, url=url)
    return _safe_send(
        _("Новый документ — {ministry}").format(ministry=ministry.name), message,
        broadcast_emails(ministry, leaders_only=document.visibility == "leaders",
                         exclude_user=document.uploaded_by),
    )


@_in_site_language
def notify_new_report(report, request=None):
    ministry = report.ministry
    url = absolute(reverse("ministries:report_detail", args=[report.pk]), request)
    message = _(
        "В служении «{ministry}» опубликован отчёт: «{title}».\n\nЧитать:\n{url}\n"
    ).format(ministry=ministry.name, title=report.title, url=url)
    return _safe_send(
        _("Новый отчёт — {ministry}").format(ministry=ministry.name), message,
        broadcast_emails(ministry, leaders_only=report.visibility == "leaders",
                         exclude_user=report.created_by),
    )


@_in_site_language
def notify_supply_request(supply, request=None):
    ministry = supply.ministry
    url = absolute(reverse("ministries:ministry_detail", args=[ministry.slug]), request)
    message = _(
        "{who} просит докупить для служения «{ministry}»:\n\n"
        "Что: {item}\nПодробности: {note}\n\nСтраница служения:\n{url}\n"
    ).format(who=_name(supply.requested_by), ministry=ministry.name, item=supply.item,
             note=supply.note or "—", url=url)
    return _safe_send(_("Нужно купить — {ministry}").format(ministry=ministry.name), message,
                      ministry_leader_emails(ministry))


@_in_site_language
def notify_join_approved(membership, request=None):
    ministry, user = membership.ministry, membership.user
    if not user.email:
        return 0
    url = absolute(reverse("ministries:ministry_detail", args=[ministry.slug]), request)
    message = _(
        "Здравствуйте, {name}!\n\n"
        "Вы приняты в служение «{ministry}». Обсуждения, график и документы — здесь:\n"
        "{url}\n\n{signature}"
    ).format(name=_name(user), ministry=ministry.name, url=url, signature=_signature())
    return _safe_send(_("Добро пожаловать в служение «{ministry}»").format(ministry=ministry.name),
                      message, [user.email])


@_in_site_language
def notify_catechumen_mentor_assigned(catechumen, request=None):
    """Tell the mentor — and the catechumen, if an address is on file."""
    mentor = catechumen.mentor
    if mentor is None:
        return 0
    sent = 0
    url = absolute(reverse("ministries:ministry_detail", args=[catechumen.ministry.slug]), request)
    if mentor.email:
        message = _(
            "Здравствуйте, {name}!\n\n"
            "Вас просят быть наставником оглашаемого: {catechumen}. Свяжитесь, "
            "пожалуйста, с ним (с ней) и сопровождайте в подготовке к Крещению.\n\n"
            "Оглашаемый с: {since}\nЗаметки: {note}\n\n{url}\n\n{signature}"
        ).format(name=_name(mentor), catechumen=catechumen.name,
                 since=catechumen.since.strftime("%d.%m.%Y"), note=catechumen.note or "—",
                 url=url, signature=_signature())
        sent += _safe_send(
            _("Вы назначены наставником — {name}").format(name=catechumen.name),
            message, [mentor.email])
    if catechumen.email:
        message = _(
            "Здравствуйте, {name}!\n\n"
            "Вашим наставником в подготовке к Крещению назначен(а) {mentor}. "
            "Он (она) скоро с вами свяжется.\n\n{signature}"
        ).format(name=catechumen.name, mentor=_name(mentor), signature=_signature())
        sent += _safe_send(_("Вам назначен наставник"), message, [catechumen.email])
    return sent


@_in_site_language
def notify_account_approvers(signup, request=None):
    """Tell the office a new account is waiting for approval.

    Only the office address: council members and ministry leaders can approve
    too, but on St Nina's site they asked not to receive these letters.
    """
    user = signup.user
    url = absolute(reverse("ministries:account_approvals"), request)
    message = _(
        "Новая учётная запись ждёт одобрения, прежде чем сможет войти.\n\n"
        "Имя: {name}\nE-mail: {email}\n\nОдобрить или отклонить:\n{url}\n"
    ).format(name=_name(user), email=user.email or "—", url=url)
    return _safe_send(_("Новая регистрация ждёт одобрения"), message, [office_email()])


@_in_site_language
def notify_account_activated(user, request=None):
    if not user.email:
        return 0
    url = absolute(reverse("ministries:login"), request)
    message = _(
        "Здравствуйте, {name}!\n\n"
        "Ваша учётная запись одобрена. Теперь можно войти и присоединиться к "
        "служениям прихода:\n{url}\n\n{signature}"
    ).format(name=_name(user), url=url, signature=_signature())
    return _safe_send(_("Ваша учётная запись одобрена"), message, [user.email])


@_in_site_language
def notify_task_assigned(task, assigned_by=None, request=None):
    user = task.assignee
    if user is None or not user.email:
        return 0
    where = (_("служение «{ministry}»").format(ministry=task.ministry.name)
             if task.ministry_id else _("совет прихода"))
    url = absolute(reverse("ministries:dashboard"), request)
    message = _(
        "Здравствуйте, {name}!\n\n"
        "{by} поручил(а) вам дело ({where}).\n\n"
        "Дело: {title}\nСрок: {due}\nПодробности: {details}\n\n"
        "Ваши дела:\n{url}\n\n{signature}"
    ).format(
        name=_name(user), by=_name(assigned_by) if assigned_by else _parish_name(),
        where=where, title=task.title,
        due=task.due_date.strftime("%d.%m.%Y") if task.due_date else "—",
        details=task.description or "—", url=url, signature=_signature(),
    )
    return _safe_send(_("Новое поручение — {title}").format(title=task.title), message, [user.email])


# ── Coffee Hour reminders ───────────────────────────────────────────────────

class CoffeeRecipient(NamedTuple):
    """Someone to remind — an account or a volunteer with only a name."""

    name: str
    email: str


def coffee_entry_names(entry):
    names = []
    for text in (entry.person_name, entry.second_person_name):
        names.extend(n.strip() for n in (text or "").split(",") if n.strip())
    return names


def coffee_entry_recipients(entry):
    """Who to remind about this Sunday.

    The week's assignments are the truth; a hand-typed week falls back to
    matching its names against the volunteer list.
    """
    recipients, seen = [], set()
    assignments = list(entry.coffee_assignments.select_related("participant__user"))
    if assignments:
        for assignment in assignments:
            person = assignment.participant
            email = person.contact_email
            if email and email.lower() not in seen:
                recipients.append(CoffeeRecipient(person.display_name, email))
                seen.add(email.lower())
        return recipients
    wanted = {name.lower() for name in coffee_entry_names(entry)}
    for user in (entry.person, entry.second_person):
        if user is not None and user.email and user.email.lower() not in seen:
            recipients.append(CoffeeRecipient(_name(user), user.email))
            seen.add(user.email.lower())
    if not wanted:
        return recipients
    for person in entry.ministry.coffee_participants.select_related("user"):
        email = person.contact_email
        if email and email.lower() not in seen and person.display_name.lower() in wanted:
            recipients.append(CoffeeRecipient(person.display_name, email))
            seen.add(email.lower())
    return recipients


def _join_names(names, conjunction):
    names = [n for n in names if n]
    if len(names) > 1:
        return f"{', '.join(names[:-1])} {conjunction} {names[-1]}"
    return names[0] if names else ""


def _coffee_reminder_body(entry, team_people, written_to, url):
    from . import coffee_hour as coffee
    from .fasting import sunday_guidance

    guidance = sunday_guidance(entry.date)
    english = (translation.get_language() or "")[:2] == "en"
    when = entry.date.strftime("%B %d, %Y") if english else coffee.ru_date(entry.date)
    greeting = _join_names(written_to, _("и")) if 0 < len(written_to) <= 5 else ""
    team = "\n".join(
        f"- {name}" if has_email else "- " + _("{name} (нет e-mail — передайте лично)").format(name=name)
        for name, has_email in team_people
    ) or "—"
    duties = "\n".join(f"- {d}" for d in coffee.duties()) or "—"
    fasting = (
        f"{guidance['label']}: {guidance['note']}\n\n" if guidance["is_fast"] else ""
    )
    opening = (_("Дорогие {names}!").format(names=greeting) if greeting
               else _("Дорогие друзья!"))
    return opening + "\n\n" + _(
        "Напоминаем: в это воскресенье, {when}, вы дежурите на трапезе после "
        "Божественной литургии. Спасибо, что служите приходской семье!\n\n"
        "{fasting}В это воскресенье дежурят:\n{team}\n\n"
        "Письмо получили все дежурные сразу. Нажмите «Ответить всем» и "
        "договоритесь, кто что принесёт, — так блюда не повторятся. Ответ на это "
        "письмо получат все, кому оно отправлено.\n\n"
        "Что нужно сделать:\n{duties}\n\n"
        "Если не можете прийти, договоритесь о замене и сообщите лидеру служения.\n\n"
        "График трапезы:\n{url}\n\n{signature}"
    ).format(when=when, fasting=fasting, team=team, duties=duties, url=url,
             signature=_signature())


def send_coffee_hour_reminder(entry, people=None, request=None, base=None):
    """Remind this Sunday's team — one e-mail addressed to all of them.

    Everybody is in the same To: header on purpose: the volunteers agree
    between themselves who brings what, and Reply All is the only way to do it
    without the office relaying messages. Reply-To is the team as well.

    The letter is in Russian, followed by the English text when the English
    catalogue has it. Returns the number of addresses it went to.
    """
    if people is None:
        people = coffee_entry_recipients(entry)
    recipients = [
        p if isinstance(p, CoffeeRecipient)
        else CoffeeRecipient(getattr(p, "display_name", None) or _name(p),
                             getattr(p, "contact_email", None) or getattr(p, "email", ""))
        for p in people
    ]
    addresses, seen = [], set()
    for r in recipients:
        email = (r.email or "").strip()
        if email and email.lower() not in seen:
            addresses.append(email)
            seen.add(email.lower())
    if not addresses:
        return 0

    # The body lists the whole team; the To: header can only hold those with
    # an address. Say which is which, so the team knows whom to telephone.
    assignments = list(entry.coffee_assignments.select_related("participant__user"))
    if assignments:
        team_people = [(a.participant.display_name, bool(a.participant.contact_email))
                       for a in assignments]
    else:
        addressed = {r.name.lower() for r in recipients if r.email and r.name}
        team_people = [(n, n.lower() in addressed) for n in coffee_entry_names(entry)] or [
            (r.name, True) for r in recipients if r.name]
    written_to = [name for name, has_email in team_people if has_email]
    url = absolute(reverse("ministries:ministry_detail", args=[entry.ministry.slug]),
                   request, base)

    with translation.override(settings.LANGUAGE_CODE):
        body = _coffee_reminder_body(entry, team_people, written_to, url)
        subject = _("Напоминание: дежурство на трапезе в воскресенье, {date}").format(
            date=entry.date.strftime("%d.%m"))
    with translation.override("en"):
        english = _coffee_reminder_body(entry, team_people, written_to, url)
    if english != body:
        body = f"{body}\n\n{'-' * 56}\n\n{english}"
    return _safe_send(subject, body, addresses, reply_to=addresses)
