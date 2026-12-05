# -*- coding: utf-8 -*-
"""The two endpoints behind the floating chat on the public site.

``history`` loads what the visitor said before (so the thread survives a page
change), ``send`` posts one message — or one photo for the gallery — and
answers it. Answering is synchronous: there is nobody to wait for, so the
visitor gets the reply in the same request and the page needs no polling.

Both endpoints sit outside ``i18n_patterns`` (one URL for both languages), so
the widget sends the page language and it is activated here.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.http import JsonResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone, translation
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import ratelimit
from .models import ChatSettings, Conversation, Message

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 2000
# How long a quiet thread stays open before the next message starts a fresh one.
CONVERSATION_IDLE_HOURS = 12
# A ceiling on what one address can spend of the parish's AI budget in an
# hour. The per-visitor limit in ChatSettings is the one the office tunes;
# this one exists because clearing a cookie starts a fresh visitor. The
# address is the visitor's own behind the Cloudflare Tunnel (chat.ratelimit).
IP_HOURLY_LIMIT = 60


def bot_available(cfg=None):
    """The office has the bot on and the server has a key."""
    cfg = cfg or ChatSettings.load()
    return bool(cfg.enabled and getattr(settings, "ANTHROPIC_API_KEY", ""))


def _activate_page_language(request):
    """Answer in the language of the page the widget is sitting on.

    It decides the wording of the fixed messages and, through ``reverse()``,
    whether the bot hands out ``/…`` (Russian) or ``/en/…`` links.
    """
    wanted = (request.POST.get("lang") or request.GET.get("lang") or "").strip()
    if wanted and wanted in dict(settings.LANGUAGES):
        translation.activate(wanted)
    return (get_language() or settings.LANGUAGE_CODE).split("-")[0]


def _contact():
    """The parish phone and e-mail from SiteSettings, else the contact page."""
    try:
        from core.models import SiteSettings

        site = SiteSettings.get_solo()
        parts = [p for p in (site.phone, site.email) if p]
    except Exception:
        parts = []
    if parts:
        return " · ".join(parts)
    try:
        return reverse("core:contact")
    except NoReverseMatch:
        return ""


def _fallback_reply():
    """What the bot says when it cannot answer — never a blank bubble."""
    return _("Простите, сейчас не получилось ответить. Свяжитесь, пожалуйста, "
             "с приходом: %(contact)s — мы с радостью поможем.") % {"contact": _contact()}


def _busy_reply():
    """What a visitor who has hit a limit is told."""
    return _("Сегодня вы задали много вопросов — спасибо за интерес! Дальше вам "
             "ответит человек: %(contact)s.") % {"contact": _contact()}


def _unavailable_reply():
    return _("Чат сейчас недоступен. Свяжитесь, пожалуйста, с приходом: "
             "%(contact)s.") % {"contact": _contact()}


def _identity(request, create=False):
    """(user, session_key) for the visitor.

    Signed-in visitors are tracked by user, everyone else by session key. The
    session is only created when they actually send something, so merely
    loading a page does not spawn a session for every visitor.
    """
    if request.user.is_authenticated:
        return request.user, ""
    key = request.session.session_key
    if not key and create:
        request.session.save()
        key = request.session.session_key
    return None, (key or "")


def _current_conversation(user, session_key, create=False, language=""):
    """The visitor's open thread, or None.

    A thread that has been quiet for ``CONVERSATION_IDLE_HOURS`` is finished:
    the next message starts a new one, so a returning visitor is not answered
    in the light of a conversation from last month.
    """
    if user is None and not session_key:
        return None
    qs = (Conversation.objects.filter(user=user) if user is not None
          else Conversation.objects.filter(user__isnull=True, session_key=session_key))
    cutoff = timezone.now() - timedelta(hours=CONVERSATION_IDLE_HOURS)
    convo = qs.filter(last_message_at__gte=cutoff).order_by("-last_message_at").first()
    if convo or not create:
        return convo
    return Conversation.objects.create(user=user, session_key=session_key or "", language=language)


def _serialize(message):
    return {
        "id": message.pk,
        "body": message.body,
        "from_bot": message.from_bot,
        "time": timezone.localtime(message.created_at).strftime("%H:%M"),
    }


def _over_daily_limit(convo, cfg):
    if not cfg.daily_message_limit:
        return False
    since = timezone.now() - timedelta(days=1)
    asked = convo.messages.filter(role=Message.ROLE_VISITOR, created_at__gte=since).count()
    # A photo leaves a visitor message too, but it is not a question: it has
    # its own daily limit and must not eat into this one.
    photos = convo.photo_submissions.filter(created_at__gte=since).count()
    return asked - photos >= cfg.daily_message_limit


@never_cache
@require_GET
def history(request):
    """Messages already in this visitor's thread (for a page load)."""
    _activate_page_language(request)
    cfg = ChatSettings.load()
    if not bot_available(cfg):
        return JsonResponse({"enabled": False, "messages": []})

    user, session_key = _identity(request, create=False)
    convo = _current_conversation(user, session_key)
    # The tail, not the head: a long thread should open on its latest turns.
    messages = (list(reversed(convo.messages.order_by("-created_at", "-pk")[:100]))
                if convo else [])
    return JsonResponse({"enabled": True, "messages": [_serialize(m) for m in messages]})


def _handle_photo(request, convo, cfg, photo, note, language):
    """A photo arrived: moderate it, then answer in the same request.

    Kept apart from the text path because it costs a different call and has
    its own limit — a photo is not a question and does not spend the visitor's
    question allowance.
    """
    from .photos import gallery_available, over_daily_photo_limit, record_and_reply, validate_photo

    if not (cfg.photo_uploads_enabled and gallery_available()):
        return JsonResponse({"error": _("Сейчас фотографии через чат не принимаются.")},
                            status=403)

    error = validate_photo(photo)
    if error:
        return JsonResponse({"error": error}, status=400)

    if over_daily_photo_limit(convo, cfg):
        return JsonResponse({"error": _(
            "Спасибо — на сегодня это все фотографии, которые принимает чат. "
            "Остальные можно прислать завтра.")}, status=429)

    try:
        submission, answer = record_and_reply(
            convo, photo, note=note, language=language,
            user=request.user if request.user.is_authenticated else None)
    except Exception:
        logger.exception("chat: the photo could not be handled")
        return JsonResponse({"error": _(
            "Простите, не получилось принять фотографию. Попробуйте ещё раз чуть позже.")},
            status=500)

    convo.save(update_fields=["last_message_at"])
    question = convo.messages.filter(role=Message.ROLE_VISITOR).order_by("-pk").first()
    return JsonResponse({
        "message": _serialize(question) if question else None,
        "reply": _serialize(answer),
        "photo_verdict": submission.verdict,
    })


@never_cache
@require_POST
def send(request):
    """Store the visitor's message and answer it."""
    language = _activate_page_language(request)
    cfg = ChatSettings.load()
    if not bot_available(cfg):
        return JsonResponse({"error": _unavailable_reply()}, status=503)

    body = (request.POST.get("body") or "").strip()[:MAX_QUESTION_CHARS]
    photo = request.FILES.get("photo")
    if not body and not photo:
        return JsonResponse({"error": _("Напишите, пожалуйста, сообщение.")}, status=400)

    if ratelimit.hit("chat", request, IP_HOURLY_LIMIT):
        return JsonResponse({"error": _busy_reply()}, status=429)

    user, session_key = _identity(request, create=True)
    convo = _current_conversation(user, session_key, create=True, language=language)
    if language and convo.language != language:
        convo.language = language
        convo.save(update_fields=["language"])

    if photo is not None:
        return _handle_photo(request, convo, cfg, photo, body, language)

    if _over_daily_limit(convo, cfg):
        return JsonResponse({"error": _busy_reply()}, status=429)

    question = Message.objects.create(conversation=convo, role=Message.ROLE_VISITOR, body=body)

    reply_text = ""
    try:
        from .ai import ChatBotError, generate_reply
        try:
            reply_text = generate_reply(
                convo.messages.all(),
                persona=cfg.persona or None,
                extra_knowledge=cfg.extra_knowledge,
                page_language=language,
            ) or ""
        except ChatBotError as e:
            logger.warning("chat bot could not reply: %s", e)
    except Exception:
        logger.exception("chat bot crashed while replying")

    if not reply_text:
        reply_text = _fallback_reply()

    answer = Message.objects.create(conversation=convo, role=Message.ROLE_BOT, body=reply_text)
    convo.save(update_fields=["last_message_at"])
    return JsonResponse({"message": _serialize(question), "reply": _serialize(answer)})
