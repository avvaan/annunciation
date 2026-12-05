"""The site's own scheduled jobs, run by ``manage.py run_scheduler``.

On the home server they run in the ``scheduler`` container of
docker-compose.yml: the same image as the site, so a job always runs the
code that is live and nobody has to edit a crontab on mimi when a feature
adds one. The host's crontab keeps only what must run outside Docker
(autodeploy and backups, deploy/crontab.example).

Times are cron expressions read in the parish's time zone (TIME_ZONE,
America/New_York): minute, hour, day of month, month, day of week
(0 or 7 = Sunday). A job whose management command is not installed is
skipped, and so is one whose ``enabled`` check says no (e.g. a sync without
its API key).

Every command here must be safe to run twice: a restart at the wrong minute
may run a ``catch_up`` job late, and a job is run again after its timeout.
"""

import datetime
from dataclasses import dataclass, field
from typing import Callable

from django.conf import settings


def _setting(name):
    return lambda: bool(getattr(settings, name, ""))


def _phones_registered():
    from api.models import Device

    return Device.objects.exists()


@dataclass(frozen=True)
class Job:
    name: str
    cron: str
    command: tuple
    # Run a missed occurrence on start if it fell within this many hours
    # (container restarts, deploys). 0: a missed run simply waits for the next.
    catch_up_hours: int = 0
    timeout_minutes: int = 30
    enabled: Callable[[], bool] = field(default=lambda: True, compare=False)
    note: str = ""


JOBS = (
    Job(
        "process_audio", "*/10 * * * *", ("process_audio",),
        timeout_minutes=120,
        note="Council recordings: transcription and draft minutes (queue).",
    ),
    Job(
        "send_council_reminders", "7 8 * * *", ("send_council_reminders",),
        catch_up_hours=10,
        note="Council: meeting and task reminders. Idempotent.",
    ),
    Job(
        "process_commemoration_notes", "0 19 * * 6", ("process_commemoration_notes",),
        catch_up_hours=12,
        note="Saturday evening: the week's notes and sorokousts into one PDF batch, "
             "waiting in the admin to be printed.",
    ),
    Job(
        "sync_chmeetings", "17 3 * * *", ("sync_chmeetings",),
        enabled=_setting("CHMEETINGS_API_KEY"),
        note="ChMeetings people → site accounts, only with CHMEETINGS_API_KEY.",
    ),
    Job(
        "send_feast_reminders", "10 15 * * *", ("send_feast_reminders",),
        catch_up_hours=6, enabled=_phones_registered,
        note="Eve of a great feast: one push notice to the phones that asked for it. "
             "Idempotent; runs only once a phone has registered.",
    ),
    Job(
        "send_coffee_hour_reminders", "41 9 * * *", ("send_coffee_hour_reminders",),
        catch_up_hours=10,
        note="Ministries: one e-mail to each Sunday's meal team, 3 and 1 days ahead. "
             "Idempotent (each reminder is recorded on the rota entry).",
    ),
)


# ── cron expressions ────────────────────────────────────────────────────────

_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))


def _field(text, low, high):
    values = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
            if step < 1:
                raise ValueError(f"bad step in {text!r}")
        if part == "*":
            start, end = low, high
        elif "-" in part:
            start, end = (int(x) for x in part.split("-", 1))
        else:
            start = end = int(part)
        if not (low <= start <= end <= high):
            raise ValueError(f"{text!r} is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return values


def parse_cron(expr):
    """Return the five value sets of a cron expression (ValueError if bad)."""
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"{expr!r}: a cron expression has five fields")
    minute, hour, dom, month, dow = (
        _field(p, lo, hi) for p, (lo, hi) in zip(parts, _RANGES)
    )
    if 7 in dow:
        dow = (dow - {7}) | {0}
    # As in cron: with both day fields restricted, either one matching is enough.
    dom_any, dow_any = parts[2] == "*", parts[4] == "*"
    return minute, hour, dom, month, dow, dom_any, dow_any


def matches(expr, moment):
    """Whether the (local, minute-precision) moment is one of the expression's."""
    minute, hour, dom, month, dow, dom_any, dow_any = parse_cron(expr)
    if moment.minute not in minute or moment.hour not in hour or moment.month not in month:
        return False
    cron_dow = (moment.weekday() + 1) % 7  # Python: Monday 0; cron: Sunday 0
    day_ok = moment.day in dom
    dow_ok = cron_dow in dow
    if dom_any and dow_any:
        return True
    if dom_any:
        return dow_ok
    if dow_any:
        return day_ok
    return day_ok or dow_ok


def due(moment, jobs=JOBS):
    """The jobs whose time is this minute."""
    moment = moment.replace(second=0, microsecond=0)
    return [job for job in jobs if matches(job.cron, moment)]


def last_occurrence(job, now, within_hours):
    """The latest scheduled minute in (now - within_hours, now], or None."""
    moment = now.replace(second=0, microsecond=0)
    for _ in range(within_hours * 60):
        if matches(job.cron, moment):
            return moment
        moment -= datetime.timedelta(minutes=1)
    return None


def missed(jobs, now, last_runs):
    """Catch-up jobs whose latest occurrence came after their last recorded run.

    ``last_runs`` maps a job name to an aware datetime (absent: never ran).
    A job never recorded is not caught up: a fresh install must not fire
    every daily job the moment it starts.
    """
    out = []
    for job in jobs:
        if not job.catch_up_hours or job.name not in last_runs:
            continue
        occurrence = last_occurrence(job, now, job.catch_up_hours)
        if occurrence and last_runs[job.name] < occurrence:
            out.append(job)
    return out
