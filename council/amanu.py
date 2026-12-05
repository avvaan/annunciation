"""Bridge between **amanu** and the parish site.

amanu (github.com/gsamat/amanu) is a free macOS application that records a
meeting, keeps the microphone and the room on separate tracks, transcribes
them with speaker names attached, and writes a summary — all into one
ordinary folder per meeting:

    ~/Recordings/2026.09.15-1900 Council/
    ├── audio.m4a          (optional — amanu can discard it after the transcript)
    ├── transcript.md      readable, with names
    ├── transcript.json    the canonical timed segments
    ├── speakers.json      which label is which person, and the evidence
    ├── summary.md         amanu's own summary of the meeting
    ├── meta.json          when it started, how long it ran, the calendar entry
    └── transcribe.log

There is no amanu server and no amanu account: the folder *is* the database.
So "connecting amanu to the site" means teaching the site to read that folder.
This module does the reading; ``council.views.amanu_ingest`` is the door the
Mac posts it through, and ``AMANU.md`` says how to set the Mac up.

**Why this is worth doing.** The site can already turn a recording into draft
minutes, but it has to transcribe first, and transcription of eight people
round a table, half of them in Russian, is the weak link — it is why
``ai_minutes`` has been through Whisper, Modulate and now AssemblyAI. amanu
does that part on the Mac that is already in the room, with the two sides of
the conversation recorded separately and the speakers named. What arrives here
is therefore a *finished transcript*, and the site skips straight to the part
it is good at: drafting the parish's own protocol, in its own format and
language (``COUNCIL_MINUTES_LANGUAGE``), from the meeting's own words.

Nothing here invents a protocol from amanu's summary. The summary is kept
beside the draft as a second reading of the same meeting — useful when a draft
looks thin — but the protocol is drafted by ``ai_minutes.draft_minutes`` from
the transcript, exactly as it is for a recording made in the browser, so both
routes produce the same kind of document. The one exception is a site with no
drafting model configured at all: rather than refuse the meeting, the import
renders amanu's summary into the protocol body and says so in the title.
"""

import json
import logging
import re
from datetime import datetime

from django.utils import timezone

logger = logging.getLogger(__name__)


class AmanuError(Exception):
    """Raised when a session folder cannot be read or imported."""


# The parts of a session folder the site reads, and the form field each one
# arrives under. Only the transcript is indispensable — everything else makes
# the record fuller, and a folder missing one of them is still worth having.
PART_FIELDS = {
    'meta': 'meta.json',
    'transcript_json': 'transcript.json',
    'transcript_md': 'transcript.md',
    'speakers': 'speakers.json',
    'summary': 'summary.md',
}

# A text part larger than this is not a transcript of a parish meeting; it is
# a mistake or an attack. Three hours of speech is well under a megabyte.
MAX_PART_BYTES = 8 * 1024 * 1024


def _load_json(raw, what):
    """Parse one of the session's JSON files, or raise."""
    if raw is None:
        return None
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode('utf-8', 'replace')
    raw = (raw or '').strip()
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise AmanuError(f'{what} is not valid JSON: {exc}') from exc
    if not isinstance(value, dict):
        raise AmanuError(f'{what} should be a JSON object.')
    return value


def _text(raw):
    if raw is None:
        return ''
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode('utf-8', 'replace')
    return (raw or '').strip()


def parse_timestamp(value):
    """Read one of amanu's ISO-8601 timestamps as an aware datetime.

    ``datetime.fromisoformat`` before Python 3.11 does not accept the
    trailing ``Z`` that amanu's ``ISO8601DateFormatter`` writes, so it is
    translated first.
    """
    if not value:
        return None
    text = str(value).strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_default_timezone())
    return parsed


def speaker_names(speakers_json):
    """``{label: name}`` for every label amanu could actually put a name to.

    A label with no name keeps printing as itself, which is honest in a way a
    guess is not — so it is left out of the map rather than mapped to ''.
    """
    if not speakers_json:
        return {}
    entries = speakers_json.get('speakers')
    if not isinstance(entries, dict):
        return {}
    names = {}
    for label, entry in entries.items():
        if isinstance(entry, dict):
            name = (entry.get('name') or '').strip()
        else:
            name = str(entry or '').strip()
        if name:
            names[str(label)] = name
    return names


def _clock(ms):
    """``123456`` → ``2:03`` — the same clock amanu prints in transcript.md."""
    total = max(0, int(ms)) // 1000
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f'{hours}:{minutes:02d}:{seconds:02d}'
    return f'{minutes}:{seconds:02d}'


def render_transcript(transcript_json, names=None, fallback_md=''):
    """One ``[mm:ss] Name: what they said`` line per segment.

    ``transcript.json`` is the canonical file — amanu never rewrites it when a
    name is learned or corrected, precisely so the raw labels survive — so the
    names are applied here, from ``speakers.json``, the same way amanu renders
    its own markdown. When the JSON is missing or unreadable, the rendered
    markdown that came with it is used instead: a slightly noisier transcript
    is better than no meeting.
    """
    names = names or {}
    segments = (transcript_json or {}).get('segments')
    if not isinstance(segments, list) or not segments:
        return _text(fallback_md)

    lines = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        text = (seg.get('text') or '').strip()
        if not text:
            continue
        label = str(seg.get('speaker') or '').strip()
        who = names.get(label, label)
        start = seg.get('start_ms')
        stamp = f'[{_clock(start)}] ' if isinstance(start, (int, float)) else ''
        lines.append(f'{stamp}{who}: {text}' if who else f'{stamp}{text}')
    rendered = '\n'.join(lines).strip()
    return rendered or _text(fallback_md)


_HEADING = re.compile(r'^(#{1,6})\s+(.*)$')
_BULLET = re.compile(r'^\s*[-*—•]\s+(.*)$')
_BOLD = re.compile(r'\*\*(.+?)\*\*')


def markdown_to_html(text):
    """Render amanu's summary.md as the small HTML the protocol template styles.

    Deliberately not a Markdown library: the summary is written to a template
    this project controls (headings, bullets, the odd bold lead-in), the
    protocol body accepts only a short list of tags, and a dependency whose job
    is to turn arbitrary text into arbitrary HTML is the wrong shape for a
    field that is rendered unescaped. Anything unrecognised becomes a
    paragraph, and every character is escaped before any tag is added.
    """
    from django.utils.html import escape

    def inline(value):
        return _BOLD.sub(r'<strong>\1</strong>', escape(value.strip()))

    html, bullets = [], []

    def close_list():
        if bullets:
            html.append('<ul>' + ''.join(f'<li>{b}</li>' for b in bullets) + '</ul>')
            bullets.clear()

    for line in _text(text).splitlines():
        stripped = line.strip()
        if not stripped:
            close_list()
            continue
        heading = _HEADING.match(stripped)
        if heading:
            close_list()
            # Everything becomes an <h3>: the protocol template numbers <h3>
            # sections itself, and a summary's own heading levels are its
            # business, not the minute book's.
            html.append(f'<h3>{inline(heading.group(2))}</h3>')
            continue
        bullet = _BULLET.match(stripped)
        if bullet:
            bullets.append(inline(bullet.group(1)))
            continue
        close_list()
        html.append(f'<p>{inline(stripped)}</p>')
    close_list()
    return ''.join(html)


def parse_session(parts):
    """Read one session folder into the fields the site stores.

    ``parts`` maps the names in ``PART_FIELDS`` to file contents (bytes or
    str). Returns a dict; raises ``AmanuError`` when there is no transcript,
    which is the one thing that makes a session worth importing.
    """
    meta = _load_json(parts.get('meta'), 'meta.json') or {}
    transcript_json = _load_json(parts.get('transcript_json'), 'transcript.json')
    speakers_json = _load_json(parts.get('speakers'), 'speakers.json')

    names = speaker_names(speakers_json)
    transcript = render_transcript(
        transcript_json, names, _text(parts.get('transcript_md')))
    if not transcript:
        raise AmanuError(
            'The session has no transcript yet. amanu writes transcript.json '
            'when transcription finishes — try again once it has, or run '
            '`amanu process <folder>` on the Mac.'
        )

    calendar = meta.get('calendar') if isinstance(meta.get('calendar'), dict) else {}
    started = parse_timestamp(meta.get('started'))
    ended = parse_timestamp(meta.get('ended'))
    duration = meta.get('duration_seconds')
    if not isinstance(duration, int) and started and ended:
        duration = int((ended - started).total_seconds())

    attendees = calendar.get('attendees')
    if not isinstance(attendees, list):
        attendees = []

    return {
        'key': str(meta.get('started') or '').strip(),
        'title': (meta.get('title') or calendar.get('title') or '').strip(),
        'started': started,
        'ended': ended,
        'duration_seconds': duration if isinstance(duration, int) else None,
        'attendees': [str(a).strip() for a in attendees if str(a).strip()],
        'app': (meta.get('app') or '').strip(),
        'engine': (transcript_json or {}).get('engine') or '',
        'model': (transcript_json or {}).get('model') or '',
        'names': names,
        'transcript': transcript,
        'summary': _text(parts.get('summary')),
        'meta': meta,
    }


def session_key(session):
    """A stable id for one meeting, so importing it twice imports it once.

    amanu's own key is the moment the recording started, which is written once
    and never revised. Where it is missing — a hand-assembled folder, an older
    version — the start of the transcript stands in, and a session with
    neither is refused rather than silently imported again on every retry.
    """
    key = (session.get('key') or '').strip()
    if key:
        return f'amanu:{key}'
    started = session.get('started')
    if started:
        return f'amanu:{started.isoformat()}'
    return ''


def meeting_for(session, *, create=True):
    """The council meeting a session belongs to.

    Matched by **date**, because that is the one fact both sides agree on: the
    parish holds one council meeting on a day, and its title on the site
    is rarely the title the Mac's calendar carries.
    A planned meeting for that day is marked held; where there is none, the
    meeting is created so the minutes have somewhere to live rather than being
    refused for want of a row somebody forgot to add.
    """
    from .models import Meeting

    when = session.get('started') or timezone.now()
    date = timezone.localtime(when).date() if timezone.is_aware(when) else when.date()

    match = (
        Meeting.objects.filter(date=date)
        .order_by('-time', '-created_at').first()
    )
    if match or not create:
        if match and match.status == Meeting.Status.PLANNED:
            match.status = Meeting.Status.HELD
            match.save(update_fields=['status'])
        return match

    title = session.get('title') or 'Заседание приходского совета'
    local = timezone.localtime(when) if timezone.is_aware(when) else when
    return Meeting.objects.create(
        title=title, date=date, time=local.time(),
        status=Meeting.Status.HELD,
    )


def _draft(session, meeting):
    """Draft the protocol body/decisions, or fall back to amanu's summary.

    Returns ``(fields, drafted)`` — ``drafted`` says whether a model wrote the
    minutes. When it did not, the protocol carries amanu's summary instead and
    is titled so nobody mistakes one for the other.
    """
    from .ai_minutes import MinutesError, draft_minutes

    try:
        return draft_minutes(session['transcript'], meeting), True
    except MinutesError as exc:
        logger.warning('No minutes model for the amanu import: %s', exc)
    except Exception:  # noqa: BLE001 — a failed draft must not lose a meeting
        logger.exception('Drafting minutes from an amanu transcript failed.')

    summary = markdown_to_html(session.get('summary'))
    if not summary:
        summary = '<p>Для этого заседания сводка не составлена.</p>'
    return {'body': summary, 'decisions': ''}, False


def import_session(session, *, user=None, meeting=None, audio=None):
    """Store one parsed session: a recording row and a draft protocol.

    Idempotent on ``session_key`` — the Mac's hook may fire twice, a retry may
    follow a timeout that in fact succeeded, and a meeting must not end up
    with two draft protocols because of it. Returns
    ``(AudioRecording, created)``.
    """
    from .ai_minutes import DRAFT_TITLE_PREFIX, SUMMARY_TITLE_PREFIX, draft_title
    from .models import AudioRecording, MeetingDocument, Protocol

    key = session_key(session)
    if not key:
        raise AmanuError(
            'The session names no start time, so it cannot be told apart from '
            'any other. Check that meta.json is included.'
        )

    existing = AudioRecording.objects.filter(external_id=key).first()
    if existing:
        return existing, False

    meeting = meeting or meeting_for(session)
    recording = AudioRecording(
        meeting=meeting,
        source=AudioRecording.Source.AMANU,
        external_id=key,
        transcript=session['transcript'],
        summary=session.get('summary', ''),
        speakers=session.get('names') or {},
        started_at=session.get('started'),
        duration_seconds=session.get('duration_seconds'),
        status=AudioRecording.Status.PROCESSING,
        uploaded_by=user,
    )
    recording.save()

    try:
        drafted, by_model = _draft(session, meeting)
        title = draft_title(
            meeting, DRAFT_TITLE_PREFIX if by_model else SUMMARY_TITLE_PREFIX,
        )
        protocol = Protocol.objects.create(
            meeting=meeting,
            title=title,
            body=drafted['body'],
            decisions=drafted['decisions'],
            council_only=True,
            is_published=False,  # a person reviews before publishing
            created_by=user,
        )
        recording.protocol = protocol
        recording.status = AudioRecording.Status.DONE
        recording.processed_at = timezone.now()
        recording.error = '' if by_model else (
            'Протокол не составлен моделью: в черновике лежит сводка amanu. '
            'Задайте OPENAI_API_KEY и выполните '
            f'`redraft_minutes {recording.pk}`, чтобы написать протокол по '
            'расшифровке (она уже здесь, повторно ничего не расшифровывается).'
        )
        recording.save()
    except Exception as exc:  # noqa: BLE001 — the transcript is already safe
        logger.exception('Importing amanu session %s failed after saving it.', key)
        recording.status = AudioRecording.Status.FAILED
        recording.error = str(exc)[:2000]
        recording.save(update_fields=['status', 'error'])
        raise

    if audio is not None:
        MeetingDocument.objects.create(
            meeting=meeting,
            title=f'Аудио — {meeting.title} ({meeting.date:%d.%m.%Y})',
            category=MeetingDocument.Category.AUDIO,
            file=audio,
            description='Записано в amanu.',
            council_only=True,
            uploaded_by=user,
        )

    return recording, True


def read_folder(path):
    """Read a session folder from disk into the ``parts`` dict.

    Used by the ``import_amanu`` management command and by the tests. The
    ingest endpoint receives the same parts over HTTP instead, so both routes
    go through exactly one parser.
    """
    import os

    if not os.path.isdir(path):
        raise AmanuError(f'{path} is not a folder.')
    parts = {}
    for field, filename in PART_FIELDS.items():
        full = os.path.join(path, filename)
        if os.path.isfile(full):
            with open(full, 'rb') as fh:
                parts[field] = fh.read()
    if not parts:
        raise AmanuError(
            f'{path} holds none of amanu\'s files — is it a session folder?'
        )
    return parts


def audio_path(path):
    """The session's audio file, if amanu kept one."""
    import os

    for name in ('audio.m4a', 'audio.mp4', 'audio.wav', 'audio.caf'):
        full = os.path.join(path, name)
        if os.path.isfile(full):
            return full
    return None


def describe(session):
    """A one-line summary of what was read, for the command and the log."""
    started = session.get('started')
    when = timezone.localtime(started).strftime('%Y-%m-%d %H:%M') if started else '?'
    minutes = (session.get('duration_seconds') or 0) // 60
    names = ', '.join(sorted(session.get('names', {}).values())) or 'no names'
    return (
        f'{when} · {minutes} min · {len(session["transcript"].splitlines())} lines '
        f'· {names}'
    )
