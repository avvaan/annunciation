"""Tell templates whether to render the floating chat (``chat/_widget.html``).

The bot shows only when the office has it switched on in the admin *and* the
server has an ``ANTHROPIC_API_KEY`` — without a key there is nothing to answer
with, so no bubble is better than one that only apologises.

The values are lazy: the one small query runs only on pages that actually
include the widget, not on every admin page or JSON view.
"""
from django.conf import settings
from django.utils.functional import SimpleLazyObject


def _flags():
    try:
        from .models import ChatSettings
        from .photos import gallery_available

        cfg = ChatSettings.load()
        enabled = bool(cfg.enabled and getattr(settings, "ANTHROPIC_API_KEY", ""))
        photos = bool(enabled and cfg.photo_uploads_enabled and gallery_available())
    except Exception:
        # Before `migrate` has created the table (a fresh checkout), the site
        # must still render — just without the chat.
        enabled = photos = False
    return enabled, photos


def chat_bot(request):
    flags = SimpleLazyObject(_flags)
    return {
        "chat_bot_enabled": SimpleLazyObject(lambda: flags[0]),
        "chat_photos_enabled": SimpleLazyObject(lambda: flags[1]),
    }
