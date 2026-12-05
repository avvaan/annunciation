"""What the home page can show from the gallery and the videos.

Wired in centrally (core.views.home); nothing here touches the home page
itself. Like St Nina's main/home.py every helper swallows its own failures:
a broken storage backend or a dead CDN costs the home page one section,
never the page.
"""
import logging

logger = logging.getLogger(__name__)

BANNER_LIMIT = 6


def banner_photos(limit=BANNER_LIMIT):
    """Approved photographs ticked *На главной (баннер)*, newest first.

    Each item: {"url": the 1760x740 crop (the original without ImageKit),
    "alt": caption, "href": the photo's album}. [] when none is ticked —
    the home page then keeps SiteSettings.hero_image / its shipped photo.
    """
    try:
        from .models import Photo

        slides = []
        for photo in (Photo.objects.filter(is_hero=True, is_approved=True,
                                           album__is_active=True)
                      .select_related("album").order_by("-created_at")[:limit]):
            slides.append({
                "url": photo.banner_url,
                "alt": photo.caption or photo.album.title,
                "href": photo.album.get_absolute_url(),
            })
        return slides
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("home: could not read the banner photographs (%s)", exc)
        return []


def recent_photographs(limit=6):
    """One photograph from each of the albums added to most recently.

    St Nina learnt that the six newest rows are in practice six pictures of
    one album, each labelled with the same name; one per album names six
    different albums. Each item: {"url", "alt", "href", "album"}.
    """
    try:
        from .models import Photo

        strip, seen = [], set()
        rows = (Photo.objects.filter(is_approved=True, album__is_active=True)
                .select_related("album").order_by("-created_at")[:400])
        for photo in rows:
            if photo.album_id in seen:
                continue
            seen.add(photo.album_id)
            strip.append({
                "url": photo.thumb_url,
                "alt": photo.caption or "",
                "href": photo.album.get_absolute_url(),
                "album": photo.album.title,
            })
            if len(strip) >= limit:
                break
        return strip
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("home: could not read the photographs (%s)", exc)
        return []


def featured_video():
    """The featured video (or, with none ticked, the newest), or None.

    Render it with {% include "gallery/_video_player.html" with video=... %}
    plus /static/css/content.css and /static/js/content.js: the poster is a
    link to the video's page, upgraded to play in place, so nothing is
    fetched from YouTube until the visitor presses play.
    """
    try:
        from .models import Video

        return Video.objects.featured().first()
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("home: could not read the featured video (%s)", exc)
        return None
