"""What the home page can show from the events (wired in centrally, in core)."""
import logging

logger = logging.getLogger(__name__)


def upcoming_events(limit=3):
    """The next public events, soonest first. [] when there are none."""
    try:
        from .models import Event

        return list(Event.objects.upcoming().select_related("ministry")[:limit])
    except Exception as exc:                      # pragma: no cover - defensive
        logger.warning("home: could not read the events (%s)", exc)
        return []
