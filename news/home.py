"""What the home page can show from the news (wired in centrally, in core).

Like St Nina's main/home.py it swallows its own failures: a broken image or
a missing table costs the home page this one section, never the page.
"""
import logging

logger = logging.getLogger(__name__)


def latest_news(limit=3):
    """The newest published posts, newest first. [] when there are none."""
    try:
        from .models import NewsPost

        return list(NewsPost.objects.published()[:limit])
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("home: could not read the news (%s)", exc)
        return []
