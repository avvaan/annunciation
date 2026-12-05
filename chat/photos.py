# -*- coding: utf-8 -*-
"""Taking a photograph from the chat into the gallery.

The moderation decision itself is in :mod:`chat.photo_moderation`; this module
is what happens afterwards — where the file goes, what the visitor is told,
and what is written down. It reuses the gallery's own ``Photo.is_approved``
flag rather than inventing a second queue: a photo set aside lands in the same
list of unapproved photos the office already works through.

**The gallery app is being built in parallel and may not be installed.**
Everything here reaches it through ``chat.integrations`` (model names and
field names in ``SOURCES['albums']`` and ``SOURCES['photos']``). Without it,
:func:`gallery_available` is False, the widget offers no photo button, and the
endpoint refuses photos politely.
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta

from django.core.files.base import ContentFile
from django.utils import timezone, translation
from django.utils.text import get_valid_filename
from django.utils.translation import gettext as _

from . import integrations
from .models import (DEFAULT_PHOTO_ALBUM_TITLE, DEFAULT_PHOTO_ALBUM_TITLE_EN,
                     ChatSettings, Message, PhotoSubmission)
from .photo_moderation import (MAX_IMAGE_BYTES, VERDICT_PUBLISH, VERDICT_REFER,
                               PhotoReviewError, guess_media_type, review_photo)

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = MAX_IMAGE_BYTES   # the review is what limits the size


def gallery_available():
    return integrations.available("photos") and integrations.available("albums")


def validate_photo(upload):
    """An error string when the upload cannot be accepted, else ''."""
    if upload is None:
        return ""
    if upload.size > MAX_UPLOAD_BYTES:
        return _("Фотография слишком большая — пришлите, пожалуйста, файл меньше 5 МБ.")
    if not guess_media_type(upload):
        return _("Пришлите, пожалуйста, фотографию в формате JPEG, PNG, GIF или WebP.")
    return ""


def over_daily_photo_limit(conversation, cfg):
    if not cfg.daily_photo_limit:
        return False
    since = timezone.now() - timedelta(days=1)
    sent = conversation.photo_submissions.filter(created_at__gte=since).count()
    return sent >= cfg.daily_photo_limit


def _has_field(model, name):
    try:
        model._meta.get_field(name)
        return True
    except Exception:
        return False


def resolve_album(cfg):
    """The gallery album for chat photos, created on first use.

    Looked up by its Russian title (the title the office sees in the admin);
    a new one is created active, with the English title filled in when the
    gallery translates album titles.
    """
    Album = integrations.model("albums")
    title_field = integrations.field("albums", "title")
    title = cfg.album_title
    with translation.override("ru"):
        lookup = f"{title_field}_ru" if _has_field(Album, f"{title_field}_ru") else title_field
        album = Album._default_manager.filter(**{lookup: title}).order_by("pk").first()
        if album is None:
            album = Album(**{title_field: title})
            if _has_field(Album, f"{title_field}_ru"):
                setattr(album, f"{title_field}_ru", title)
            if _has_field(Album, f"{title_field}_en") and title == DEFAULT_PHOTO_ALBUM_TITLE:
                setattr(album, f"{title_field}_en", DEFAULT_PHOTO_ALBUM_TITLE_EN)
            if _has_field(Album, "is_active"):
                album.is_active = True
            album.save()
    return album


def _store_photo(cfg, data, filename, caption, approved, uploader_name="",
                 uploader_email="", user=None):
    """Save the file as a gallery photo. Returns ``(photo_id, album_url)``.

    Only the fields the gallery's Photo actually has are set; the names come
    from ``integrations.SOURCES['photos']``.
    """
    Photo = integrations.model("photos")
    album = resolve_album(cfg)

    def put(our_name, value):
        attr = integrations.field("photos", our_name)
        if _has_field(Photo, attr):
            setattr(photo, attr, value)

    photo = Photo()
    put("album", album)
    with translation.override("ru"):
        put("caption", caption[:300])
    put("approved", approved)
    put("uploader_name", uploader_name[:200])
    put("uploader_email", uploader_email[:254])
    if user is not None:
        put("uploaded_by", user)
    image = getattr(photo, integrations.field("photos", "image"))
    image.save(filename, ContentFile(data), save=False)
    photo.save()
    return photo.pk, integrations.detail_url("albums", album)


def _filename(upload):
    raw = os.path.basename(getattr(upload, "name", "") or "") or "photo.jpg"
    try:
        name = get_valid_filename(raw)
    except Exception:
        name = "photo.jpg"
    return (name or "photo.jpg")[-80:]


def handle_photo(conversation, upload, note="", language="ru", user=None,
                 uploader_name="", uploader_email=""):
    """Moderate one photo and act on the verdict.

    Returns ``(submission, reply_text)``. ``reply_text`` is what the bot says
    in the chat — in the page language, always something.
    """
    cfg = ChatSettings.load()
    data = upload.read()
    media_type = guess_media_type(upload)

    try:
        result = review_photo(data, media_type, note=note, language=language)
    except PhotoReviewError as exc:
        # Failing towards a person, never towards publishing.
        logger.warning("chat photo review failed: %s", exc)
        result = {"verdict": VERDICT_REFER, "reason": "", "caption": ""}

    verdict = result["verdict"]
    caption = result["caption"] or note.strip()[:300]

    photo_id, album_url = None, ""
    if verdict in (VERDICT_PUBLISH, VERDICT_REFER):
        try:
            photo_id, album_url = _store_photo(
                cfg, data, _filename(upload), caption,
                approved=(verdict == VERDICT_PUBLISH),
                uploader_name=uploader_name, uploader_email=uploader_email, user=user)
        except Exception:
            logger.exception("chat: the photo could not be saved to the gallery")
            submission = PhotoSubmission.objects.create(
                conversation=conversation, verdict=PhotoSubmission.VERDICT_REFERRED,
                reason="", caption=caption[:300], note=note[:500])
            return submission, _("Не получилось сохранить фотографию. Пожалуйста, "
                                 "попробуйте позже или пришлите её в приход по почте.")

    if verdict == VERDICT_PUBLISH:
        stored = PhotoSubmission.VERDICT_PUBLISHED
        reply = _("Спасибо — ваша фотография уже в галерее прихода.")
        if album_url:
            reply += " " + album_url
    elif verdict == VERDICT_REFER:
        stored = PhotoSubmission.VERDICT_REFERRED
        reply = _("Спасибо! Фотография передана в приход: её посмотрят, прежде "
                  "чем поместить в галерею.")
    else:
        stored = PhotoSubmission.VERDICT_REJECTED
        reply = _("Спасибо, что прислали, но эту фотографию мы не можем поместить "
                  "в галерею прихода.")

    if result["reason"]:
        reply += " " + result["reason"]

    submission = PhotoSubmission.objects.create(
        conversation=conversation,
        photo_id=photo_id,
        verdict=stored,
        reason=result["reason"][:400],
        caption=caption[:300],
        note=note[:500],
    )
    return submission, reply


def record_and_reply(conversation, upload, note="", language="ru", user=None):
    """The whole flow, including the two chat messages it produces."""
    visitor_text = note.strip() or _("(фотография)")
    Message.objects.create(conversation=conversation, role=Message.ROLE_VISITOR,
                           body=visitor_text[:2000])
    name = ""
    if user is not None:
        name = (user.get_full_name() or user.get_username() or "").strip()
    submission, reply = handle_photo(
        conversation, upload, note=note, language=language, user=user,
        uploader_name=name, uploader_email=(getattr(user, "email", "") or "") if user else "",
    )
    answer = Message.objects.create(conversation=conversation, role=Message.ROLE_BOT, body=reply)
    return submission, answer
