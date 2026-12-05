"""The Coffee Hour rota as a small JSON API — for a parish assistant or app.

A script (or a chat assistant) reads the whole rota and puts people on (or
takes them off) a Sunday, with no login session:

* ``GET  /api/ministries/coffee-hour/``           — volunteers, cycle, Sundays
* ``POST /api/ministries/coffee-hour/assign/``    — put people on a Sunday
* ``POST /api/ministries/coffee-hour/unassign/``  — take people off a Sunday
* ``POST /api/ministries/coffee-hour/cycle/``     — move the cycle's start date

Auth: ``Authorization: Bearer <token>``, checked against
``settings.COFFEE_HOUR_API_TOKEN_SHA256`` (blank switches the API off). Only
the token's SHA-256 is kept in settings.

Nothing here decides anything about the rota. Assigning and unassigning go
through ``coffee_hour.assign`` / ``coffee_hour.unassign_from_date`` — the
same calls the leader's drag-and-drop makes — moving the cycle goes through
``coffee_hour.set_cycle_start``, as the leader's settings form does, and the
cycle is ``coffee_hour.cycle_progress`` as it stands. What this module adds
is only what a caller with no page in front of it needs: every id checked
before anything is written, ``dry_run``, and a plain answer about what
changed.
"""
import hashlib
import hmac
import json
import logging
from datetime import date

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from . import coffee_hour as coffee
from .fasting import guidance_map
from .models import CoffeeHourParticipant, Ministry

logger = logging.getLogger(__name__)

# How many past Sundays the state carries — the same twelve the rota's
# "previously covered" table shows.
RECENT_WEEKS = 12
MAX_WEEKS_AHEAD = 52
# How far from today a write may reach. The leader's page has no such limit,
# but it also can't be handed a mistyped year; this keeps one off the rota.
MAX_DAYS_BACK = 366
MAX_DAYS_AHEAD = 2 * 366
MAX_PARTICIPANTS = 50
MAX_ID = 2 ** 63 - 1  # BigAutoField


class ApiError(Exception):
    """A request problem the caller can fix — answered with ``status``."""

    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def bearer_matches(auth_header, expected_sha256):
    """True when ``Authorization: Bearer <token>`` hashes to ``expected_sha256``.

    A blank expected hash means the endpoint is switched off.
    """
    expected = (expected_sha256 or '').strip().lower()
    if not expected or not auth_header:
        return False
    scheme, _, token = auth_header.partition(' ')
    token = token.strip()
    if scheme.lower() != 'bearer' or not token:
        return False
    digest = hashlib.sha256(token.encode('utf-8')).hexdigest()
    return hmac.compare_digest(digest, expected)


def token_is_valid(auth_header):
    return bearer_matches(auth_header, getattr(settings, 'COFFEE_HOUR_API_TOKEN_SHA256', ''))


def _error(message, status, **extra):
    return JsonResponse({'ok': False, 'error': message, **extra}, status=status)


def _api_view(method):
    """CSRF-exempt, one HTTP method, bearer token, and JSON for every failure.

    The method is checked before the token, as the blog's endpoint does.
    """
    def decorator(view):
        @csrf_exempt
        def wrapped(request):
            if request.method != method:
                response = _error('method not allowed', 405)
                response['Allow'] = method
                return response
            if not token_is_valid(request.headers.get('Authorization', '')):
                return _error('unauthorized', 401)
            try:
                return view(request)
            except ApiError as exc:
                return _error(str(exc), exc.status, **exc.extra)
        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__
        return wrapped
    return decorator


# ── Reading the request ───────────────────────────────────────────────────────

def _json_body(request):
    try:
        data = json.loads(request.body.decode('utf-8') or '{}')
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ApiError('body must be JSON')
    if not isinstance(data, dict):
        raise ApiError('body must be a JSON object')
    return data


def _ministry(slug=None):
    """The rota being worked on: ``slug`` if given, else the parish's one.

    The default is the public Coffee Hour page's; a named ministry must pass
    the same test the leader's views apply.
    """
    if slug is not None and not isinstance(slug, str):
        raise ApiError('ministry must be a slug')
    slug = (slug or '').strip()
    if slug:
        ministry = Ministry.objects.filter(slug=slug, is_active=True).first()
    else:
        ministry = coffee.coffee_ministry()
    if ministry is None or not ministry.is_coffee_hour:
        raise ApiError('no such Coffee Hour ministry', 404)
    return ministry


def _sunday(raw, field='date'):
    if not isinstance(raw, str):
        raise ApiError(f'{field} is required, as YYYY-MM-DD')
    try:
        day = date.fromisoformat(raw.strip())
    except ValueError:
        raise ApiError(f'{field} must be YYYY-MM-DD')
    if day.weekday() != coffee.SUNDAY_WEEKDAY:
        raise ApiError(f'{day.isoformat()} is not a Sunday')
    offset = (day - timezone.localdate()).days
    if not -MAX_DAYS_BACK <= offset <= MAX_DAYS_AHEAD:
        raise ApiError(
            f'{field} must be within {MAX_DAYS_BACK} days back and '
            f'{MAX_DAYS_AHEAD} days ahead of today')
    return day


def _participant_ids(raw):
    """A non-empty list of ids, duplicates dropped, order kept."""
    if not isinstance(raw, list) or not raw:
        raise ApiError('participant_ids must be a non-empty list of ids')
    if len(raw) > MAX_PARTICIPANTS:
        raise ApiError(f'at most {MAX_PARTICIPANTS} participant_ids at a time')
    ids = []
    for value in raw:
        text = value.strip() if isinstance(value, str) else ''
        if text.isascii() and text.isdigit():
            value = int(text)
        valid = isinstance(value, int) and not isinstance(value, bool)
        if not valid or not 1 <= value <= MAX_ID:
            raise ApiError('participant_ids must be a non-empty list of ids')
        if value not in ids:
            ids.append(value)
    return ids


def _dry_run(raw):
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ApiError('dry_run must be true or false')
    return raw


def _participants(ministry, ids, active_only):
    """The volunteers for ``ids``, in the order asked — every one, or a 400."""
    found = {
        p.pk: p for p in
        CoffeeHourParticipant.objects.filter(ministry=ministry, pk__in=ids)
        .select_related('user')
    }
    unknown = [pk for pk in ids if pk not in found]
    if unknown:
        raise ApiError(
            'not volunteers on this rota', unknown_participant_ids=unknown)
    if active_only:
        inactive = [pk for pk in ids if not found[pk].is_active]
        if inactive:
            raise ApiError(
                'inactive volunteers cannot be assigned',
                inactive_participant_ids=inactive)
    return [found[pk] for pk in ids]


def _write_request(request):
    data = _json_body(request)
    ministry = _ministry(request.GET.get('ministry') or data.get('ministry'))
    day = _sunday(data.get('date'))
    ids = _participant_ids(data.get('participant_ids'))
    dry_run = _dry_run(data.get('dry_run'))
    return ministry, day, ids, dry_run


# ── Writing the answer ────────────────────────────────────────────────────────

def _assignment_json(assignment):
    return {
        'participant_id': assignment.participant_id,
        'display_name': assignment.participant.display_name,
        'order': assignment.order,
    }


def _entry_json(entry):
    return {
        'id': entry.pk,
        'date': entry.date.isoformat(),
        # The text the PDF and the reminder read. Mirrors the assignments,
        # or holds names typed by hand on a week that has none.
        'person': entry.person_label,
        'second_person': entry.second_person_label,
        'note': entry.note,
    }


def _team(ministry, day):
    entry = coffee.entry_for_date(ministry, day)
    if entry is None:
        return []
    return [
        _assignment_json(a)
        for a in entry.coffee_assignments.select_related('participant__user')
    ]


def _fasting_json(fasting):
    keys = ('key', 'is_fast', 'label_ru', 'label_en', 'note_ru', 'note_en',
            'is_custom', 'source')
    return {k: fasting.get(k) for k in keys}


def _week_json(sunday, entry, assignments, fasting, other_entries=()):
    return {
        'date': sunday.isoformat(),
        'label_ru': coffee.ru_date(sunday),
        'fasting': _fasting_json(fasting),
        'entry': _entry_json(entry) if entry else None,
        'other_entries': [_entry_json(e) for e in other_entries],
        'assignments': [_assignment_json(a) for a in assignments],
    }


def _cycle_json(ministry, cycle):
    return {
        'started_on': (
            ministry.cycle_started_on.isoformat()
            if ministry.cycle_started_on else None
        ),
        'size': cycle['size'],
        'complete': cycle['complete'],
        'served_ids': sorted(cycle['served']),
        'remaining_ids': [p.pk for p in cycle['remaining']],
    }


def rota_state(ministry, weeks_ahead=coffee.DEFAULT_WEEKS_AHEAD):
    """Everything the assistant reads, as plain JSON-able data."""
    volunteers = coffee.flag_duplicates(coffee.volunteers(ministry))
    cycle = coffee.cycle_progress(ministry, [v for v in volunteers if v.is_active])

    start = coffee.next_sunday()
    upcoming = coffee.build_weeks(ministry, start=start, weeks=weeks_ahead)
    next_on = {}
    for week in upcoming:
        for participant_id in week['assigned_ids']:
            next_on.setdefault(participant_id, week['sunday'])

    past = list(
        ministry.schedule_entries.filter(date__lt=coffee.week_start(start))
        .prefetch_related('coffee_assignments__participant__user')
        .order_by('-date')[:RECENT_WEEKS]
    )
    past_fasting = guidance_map([e.date for e in past])

    return {
        'ok': True,
        'today': timezone.localdate().isoformat(),
        'ministry': {
            'slug': ministry.slug,
            'name': ministry.name,
            'team_size': coffee.team_size(ministry),
            'one_turn_per_cycle': bool(ministry.one_turn_per_cycle),
        },
        'cycle': _cycle_json(ministry, cycle),
        'volunteers': [
            {
                'id': v.pk,
                'display_name': v.display_name,
                'is_active': v.is_active,
                'order': v.order,
                'user_id': v.user_id,
                'pairing_note': v.pairing_note,
                'served_marked_on': (
                    v.served_marked_on.isoformat() if v.served_marked_on else None
                ),
                'served_this_cycle': v.pk in cycle['served'],
                'next_scheduled_on': (
                    next_on[v.pk].isoformat() if v.pk in next_on else None
                ),
                'possible_duplicate': v.possible_duplicate,
            }
            for v in volunteers
        ],
        'upcoming': [
            _week_json(
                week['sunday'], week['entry'], week['assignments'],
                week['fasting'], week['extra_entries'],
            )
            for week in upcoming
        ],
        'recent': [
            _week_json(
                entry.date, entry, entry.coffee_assignments.all(),
                past_fasting[entry.date],
            )
            for entry in past
        ],
    }


# ── Endpoints ─────────────────────────────────────────────────────────────────

@_api_view('GET')
def coffee_hour_state(request):
    """The whole rota. ``?ministry=<slug>`` and ``?weeks=<1-52>`` optional."""
    ministry = _ministry(request.GET.get('ministry'))
    try:
        weeks = int(request.GET.get('weeks') or coffee.DEFAULT_WEEKS_AHEAD)
    except ValueError:
        raise ApiError('weeks must be a number')
    if not 1 <= weeks <= MAX_WEEKS_AHEAD:
        raise ApiError(f'weeks must be between 1 and {MAX_WEEKS_AHEAD}')
    return JsonResponse(rota_state(ministry, weeks_ahead=weeks))


@_api_view('POST')
def coffee_hour_assign(request):
    """Add volunteers to a Sunday's team. Already there is a no-op."""
    ministry, day, ids, dry_run = _write_request(request)
    people = _participants(ministry, ids, active_only=True)

    entry = coffee.entry_for_date(ministry, day)
    on_already = (
        set(entry.coffee_assignments.values_list('participant_id', flat=True))
        if entry else set()
    )
    to_add = [p for p in people if p.pk not in on_already]

    # Things a leader would see on the page and think twice about — the
    # leader's own controls allow them, so the API does too, and says so.
    warnings = []
    if day < timezone.localdate():
        warnings.append(f'{day.isoformat()} is in the past')
    if ministry.one_turn_per_cycle:
        served = coffee.cycle_progress(ministry)['served']
        warnings.extend(
            f'{p.display_name} (id {p.pk}) has already had a turn this cycle'
            for p in to_add if p.pk in served
        )
    size = len(on_already) + len(to_add)
    if size > coffee.team_size(ministry):
        warnings.append(
            f'{size} people on {day.isoformat()}, '
            f'the team size is {coffee.team_size(ministry)}')

    if dry_run:
        team = _team(ministry, day)
        last = max((a['order'] for a in team), default=-1)
        team.extend(
            {'participant_id': p.pk, 'display_name': p.display_name,
             'order': last + 1 + index}
            for index, p in enumerate(to_add)
        )
    else:
        with transaction.atomic():
            for participant in to_add:
                coffee.assign(ministry, day, participant)
        team = _team(ministry, day)

    added = [p.pk for p in to_add]
    logger.info('Coffee Hour API: assign %s to %s on %s (dry_run=%s)',
                added, ministry.slug, day.isoformat(), dry_run)
    return JsonResponse({
        'ok': True,
        'dry_run': dry_run,
        'date': day.isoformat(),
        'added_ids': added,
        'already_assigned_ids': [p.pk for p in people if p.pk in on_already],
        'warnings': warnings,
        'team': team,
    })


@_api_view('POST')
def coffee_hour_unassign(request):
    """Take volunteers off a Sunday. Not on it is a no-op."""
    ministry, day, ids, dry_run = _write_request(request)
    # Inactive volunteers may still be on a Sunday, so they can come off it.
    people = _participants(ministry, ids, active_only=False)

    entry = coffee.entry_for_date(ministry, day)
    on_now = (
        set(entry.coffee_assignments.values_list('participant_id', flat=True))
        if entry else set()
    )
    to_remove = [p for p in people if p.pk in on_now]

    if dry_run:
        team = [t for t in _team(ministry, day)
                if t['participant_id'] not in {p.pk for p in to_remove}]
    else:
        with transaction.atomic():
            for participant in to_remove:
                coffee.unassign_from_date(ministry, day, participant)
        team = _team(ministry, day)

    removed = [p.pk for p in to_remove]
    logger.info('Coffee Hour API: unassign %s from %s on %s (dry_run=%s)',
                removed, ministry.slug, day.isoformat(), dry_run)
    return JsonResponse({
        'ok': True,
        'dry_run': dry_run,
        'date': day.isoformat(),
        'removed_ids': removed,
        'not_assigned_ids': [p.pk for p in people if p.pk not in on_now],
        # A Sunday emptied this way is deleted, as on the page (or would be,
        # on a dry run).
        'week_removed': bool(removed) and not team,
        'team': team,
    })


@_api_view('POST')
def coffee_hour_cycle(request):
    """Move the start of the current cycle to ``started_on`` (a Sunday).

    Turns before the new start stop counting; hand-marked turns before it are
    cleared, as ``coffee_hour.set_cycle_start`` does for the leader's form.
    A dry run makes the change inside a transaction that is rolled back, so the
    cycle it answers with is the one the real call would leave.
    """
    data = _json_body(request)
    ministry = _ministry(request.GET.get('ministry') or data.get('ministry'))
    day = _sunday(data.get('started_on'), field='started_on')
    dry_run = _dry_run(data.get('dry_run'))

    previous = ministry.cycle_started_on
    # set_cycle_start clears every volunteer's mark, active or not.
    cleared = list(
        CoffeeHourParticipant.objects
        .filter(ministry=ministry, served_marked_on__lt=day)
        .order_by('pk').values_list('pk', flat=True)
    )

    with transaction.atomic():
        coffee.set_cycle_start(ministry, day)
        cycle = _cycle_json(ministry, coffee.cycle_progress(ministry))
        if dry_run:
            transaction.set_rollback(True)
    if dry_run:
        ministry.refresh_from_db(fields=['cycle_started_on'])

    logger.info('Coffee Hour API: cycle of %s from %s to %s, cleared marks %s '
                '(dry_run=%s)', ministry.slug,
                previous.isoformat() if previous else None, day.isoformat(),
                cleared, dry_run)
    return JsonResponse({
        'ok': True,
        'dry_run': dry_run,
        'previous_started_on': previous.isoformat() if previous else None,
        'started_on': day.isoformat(),
        'cleared_marks': cleared,
        'cycle': cycle,
    })
