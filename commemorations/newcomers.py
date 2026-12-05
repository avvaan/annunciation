"""Карточка гостя после отправки (с донорского main/newcomer_services.py).

Три вещи, все после фиксации — откат не должен никому написать и не
должен оставить лишнего подписчика:
  · письмо канцелярии, чтобы человеку позвонили;
  · приветственное письмо самому гостю;
  · подписка на новости прихода — через тот же newsletter.Subscriber и то
    же подтверждение по ссылке, что и форма подписки, а не параллельный
    список.
И стык с оглашением: make_inquirer().
"""

import logging

from django.apps import apps
from django.db import transaction
from django.urls import reverse
from django.utils import translation
from django.utils.formats import date_format
from django.utils.translation import gettext as _

from .mail import absolute_url, admin_change_url, office_recipients, send_logged

logger = logging.getLogger(__name__)


def notify_staff_new_newcomer(newcomer, request=None):
    birthday = "—"
    if newcomer.birthday:
        with translation.override("ru"):
            birthday = date_format(newcomer.birthday, "j E Y")
    lines = [
        "На сайте оставили карточку гостя — человек впервые в приходе.",
        "",
        f"Имя: {newcomer.name}",
        f"E-mail: {newcomer.email}",
        f"Телефон: {newcomer.phone}",
        f"Адрес: {newcomer.address or '—'}",
        f"День рождения: {birthday}",
        f"Новости прихода: {'да' if newcomer.wants_newsletter else 'нет'}",
    ]
    if newcomer.wants_catechesis:
        lines.append("Отметил(а): хочет узнать о вере, думает о крещении (оглашение).")
    lines += ["", f"Карточка в админке: {admin_change_url(newcomer, request)}"]
    return send_logged(
        f"Карточка гостя: {newcomer.name}", "\n".join(lines), office_recipients(),
        reply_to=newcomer.email,
    )


def _welcome(newcomer):
    from core.models import SiteSettings

    site = SiteSettings.get_solo()
    parts = [
        _("Здравствуйте, %(name)s!") % {"name": newcomer.name}, "",
        _("Спасибо, что познакомились с нами. Мы рады, что вы пришли: скоро с вами "
          "свяжутся из прихода, чтобы встретить вас и ответить на ваши вопросы."),
        "",
        _("Приходите на любую службу — православный вы, присматриваетесь к вере "
          "или просто хотите посмотреть."),
        "", _("С любовью о Христе,"), site.parish_name,
    ]
    return _("Добро пожаловать — %(parish)s") % {"parish": site.parish_name}, "\n".join(parts)


def send_welcome_email(newcomer):
    if not newcomer.email:
        return False
    with translation.override(newcomer.language or "ru"):
        subject, body = _welcome(newcomer)
    return send_logged(subject, body, [newcomer.email])


def add_to_newsletter(newcomer, request=None):
    """Подписать гостя на новости — с подтверждением по ссылке.

    Уже подтверждённому подписчику второе письмо не шлём. Пользуемся только
    полями, которые у Subscriber есть сейчас (email, name, is_active,
    confirmation_token): приложение рассылки ведёт другой участок.
    """
    from newsletter.models import Subscriber

    email = (newcomer.email or "").strip().lower()
    if not email:
        return None
    subscriber, created = Subscriber.objects.get_or_create(
        email=email, defaults={"name": newcomer.name},
    )
    if not created and not subscriber.name:
        subscriber.name = newcomer.name
        subscriber.save(update_fields=["name"])
    if not subscriber.is_active:
        confirm_url = absolute_url(
            reverse("newsletter:confirm", args=[subscriber.confirmation_token]), request,
        )
        with translation.override(newcomer.language or "ru"):
            subject = _("Подтвердите подписку на новости прихода")
            body = _("Чтобы подтвердить подписку, перейдите по ссылке: %(url)s") % {
                "url": confirm_url}
        send_logged(subject, body, [subscriber.email])
    return subscriber


# ── стык с оглашением (участок ministries) ──────────────────────────────────

def _inquirer_model():
    """ministries.Inquirer — список интересующихся у служения катехизаторов.
    Модель переносит другой участок; пока её нет — None, и ничего не ломается."""
    try:
        return apps.get_model("ministries", "Inquirer")
    except LookupError:
        return None


def make_inquirer(newcomer):
    """Поставить гостя в список интересующихся (оглашение). Идемпотентно.

    Контракт с участком ministries (модель донора council.Inquirer):
    поля name, phone, email, address, age, ministry, admin_notes — берутся
    те, что у модели есть; служение — ministries.models.catechesis_ministry(),
    если такая функция есть. Номер созданной записи хранится в
    Newcomer.inquirer_id. Если модели нет или запись не создаётся (например,
    у модели обязательное поле, которого в карточке нет), возвращает None,
    пишет в лог и ничего не роняет: гость остаётся в карточках, канцелярия
    передаст его вручную.
    """
    Inquirer = _inquirer_model()
    if Inquirer is None:
        return None
    if newcomer.inquirer_id:
        existing = Inquirer.objects.filter(pk=newcomer.inquirer_id).first()
        if existing is not None:
            return existing

    fields = {field.name for field in Inquirer._meta.get_fields()}
    values = {}
    for name, value in (
        ("name", newcomer.name),
        ("phone", newcomer.phone),
        ("email", newcomer.email),
        ("address", newcomer.address),
        ("age", newcomer.age),
        ("birthday", newcomer.birthday),
    ):
        if name in fields and value not in (None, ""):
            values[name] = value
    if "ministry" in fields:
        try:
            from ministries.models import catechesis_ministry
        except ImportError:
            catechesis_ministry = None
        ministry = catechesis_ministry() if catechesis_ministry else None
        if ministry is not None:
            values["ministry"] = ministry
    if "admin_notes" in fields:
        values["admin_notes"] = f"С карточки гостя на сайте (№{newcomer.pk})."

    try:
        with transaction.atomic():
            inquirer = Inquirer.objects.create(**values)
    except Exception:  # noqa: BLE001 — чужая модель, любые её требования
        logger.exception("Could not add newcomer #%s to the inquirer list", newcomer.pk)
        return None
    newcomer.inquirer_id = inquirer.pk
    newcomer.save(update_fields=["inquirer_id", "updated_at"])
    return inquirer


def notify_new_newcomer(newcomer, request=None):
    """Письма, подписка и оглашение — после фиксации."""
    transaction.on_commit(lambda: notify_staff_new_newcomer(newcomer, request))
    transaction.on_commit(lambda: send_welcome_email(newcomer))
    if newcomer.wants_newsletter:
        transaction.on_commit(lambda: add_to_newsletter(newcomer, request))
    if newcomer.wants_catechesis:
        transaction.on_commit(lambda: make_inquirer(newcomer))
