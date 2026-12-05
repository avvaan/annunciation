"""Audio → meeting-minutes pipeline using OpenAI.

1. Transcribe the recording with a speech-to-text model (Whisper).
2. Ask a chat model to turn the transcript into structured minutes
   (summary + decisions) as simple HTML, shown sanitized on the protocol page.
"""

import logging
import os
import shutil
import subprocess
import tempfile

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# OpenAI's transcription endpoint rejects a single request larger than 25 MB.
# We work around it: oversized uploads are transcoded to a compact speech codec
# (mono Opus at a low bitrate) and, only if the meeting is genuinely enormous,
# split into time-based chunks that are each transcribed and stitched together.
MAX_AUDIO_BYTES = 25 * 1024 * 1024
# Leave headroom under the hard limit for multipart/encoding overhead.
SAFE_AUDIO_BYTES = 24 * 1024 * 1024
# Hard ceiling on what we'll even accept for upload (post-compression a meeting
# this long still fits comfortably). Mostly a guard against runaway files.
MAX_UPLOAD_BYTES = 500 * 1024 * 1024
# Speech-optimized encode: mono, 16 kHz, ~16 kbps Opus. One hour ≈ 7 MB.
_OPUS_BITRATE = '16k'
# When even the compressed file exceeds the limit, cut it into chunks this long.
# At 16 kbps a 30-minute chunk is ~3.6 MB — safely under the limit.
_CHUNK_SECONDS = 30 * 60


class MinutesError(Exception):
    pass


# Per-request timeout (seconds) so a stalled OpenAI call fails loudly instead of
# hanging the worker forever. Transcription of one chunk is well under this.
_REQUEST_TIMEOUT = 300


def _client():
    if not settings.OPENAI_API_KEY:
        raise MinutesError('OPENAI_API_KEY не задан.')
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover
        raise MinutesError('The openai package is not installed.') from exc
    return OpenAI(
        api_key=settings.OPENAI_API_KEY,
        timeout=_REQUEST_TIMEOUT,
        max_retries=1,
    )


def _ffmpeg():
    """Path to the ffmpeg binary, or None if it isn't installed.

    A system ffmpeg wins; otherwise the static build that the imageio-ffmpeg
    wheel ships (requirements.txt), which is how the Docker image gets one.
    """
    path = shutil.which('ffmpeg')
    if path:
        return path
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # not installed, or no binary for this platform
        return None


def _compress(data, ffmpeg):
    """Transcode arbitrary audio to mono 16 kHz Opus. Returns bytes or None."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, 'in')
        out = os.path.join(tmp, 'out.ogg')
        with open(src, 'wb') as fh:
            fh.write(data)
        try:
            subprocess.run(
                [ffmpeg, '-y', '-i', src, '-vn', '-ac', '1', '-ar', '16000',
                 '-c:a', 'libopus', '-b:a', _OPUS_BITRATE, out],
                check=True, capture_output=True, timeout=900,
            )
            with open(out, 'rb') as fh:
                return fh.read()
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning('Audio compression failed: %s', exc)
            return None


def _chunk(data, ffmpeg, suffix='.ogg'):
    """Split audio into time-based chunks. Returns a list of (name, bytes)."""
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, 'in' + suffix)
        with open(src, 'wb') as fh:
            fh.write(data)
        pattern = os.path.join(tmp, 'part-%03d' + suffix)
        try:
            subprocess.run(
                [ffmpeg, '-y', '-i', src, '-f', 'segment',
                 '-segment_time', str(_CHUNK_SECONDS), '-c', 'copy', pattern],
                check=True, capture_output=True, timeout=900,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning('Audio chunking failed: %s', exc)
            return None
        parts = []
        for name in sorted(os.listdir(tmp)):
            if not name.startswith('part-'):
                continue
            with open(os.path.join(tmp, name), 'rb') as fh:
                blob = fh.read()
            # Skip the empty tail segment ffmpeg sometimes emits — too small to
            # hold any speech, and Whisper rejects empty audio.
            if len(blob) > 2 * 1024:
                parts.append((name, blob))
        return parts or None


def _prepare_audio(data, filename):
    """Return a list of (name, bytes) pieces, each within the 25 MB limit."""
    if len(data) <= MAX_AUDIO_BYTES:
        return [(filename, data)]

    ffmpeg = _ffmpeg()
    if not ffmpeg:
        raise MinutesError(
            f'Файл занимает {len(data) // (1024*1024)} МБ при пределе 25 МБ, а '
            'сжатие звука на сервере недоступно (нет ffmpeg). Сохраните запись '
            'с меньшим битрейтом и загрузите снова.'
        )

    compressed = _compress(data, ffmpeg)
    source = compressed if compressed is not None else data
    if compressed is not None and len(compressed) <= MAX_AUDIO_BYTES:
        return [('audio.ogg', compressed)]

    # Still too big (a very long meeting) — split into chunks and stitch.
    suffix = '.ogg' if compressed is not None else os.path.splitext(filename)[1] or '.webm'
    parts = _chunk(source, ffmpeg, suffix=suffix)
    if not parts or any(len(blob) > MAX_AUDIO_BYTES for _, blob in parts):
        raise MinutesError(
            f'Файл занимает {len(data) // (1024*1024)} МБ, и его не удалось '
            'ужать ниже 25 МБ. Запишите заседание несколькими частями.'
        )
    return parts


def transcribe(file_field):
    """Return the transcript text for an uploaded recording.

    Three recognisers, tried in this order:

    1. **AssemblyAI** (``ASSEMBLYAI_API_KEY``) — the preferred one. It
       handles Russian properly and diarises, so a meeting round one table
       comes back as several speakers rather than one wall of text. It is also
       the engine amanu uses on the Mac (see ``AMANU.md``), so both routes into
       the minute book hear the meeting the same way.
    2. **Modulate Velma** (``MODULATE_API_KEY``) — the previous preference,
       kept because it is configured and costs nothing to leave in place.
    3. **OpenAI Whisper** — always there when ``OPENAI_API_KEY`` is set, and
       the only one that needs no second account.

    Each falls through to the next on failure, but only while there *is* a
    next: the last engine configured raises, so a bad key is a loud error
    rather than a silent downgrade.
    """
    engines = []
    if getattr(settings, 'ASSEMBLYAI_API_KEY', ''):
        from . import assemblyai
        engines.append(('AssemblyAI', assemblyai.transcribe, assemblyai.AssemblyAIError))
    if getattr(settings, 'MODULATE_API_KEY', ''):
        from . import modulate
        engines.append(('Modulate', modulate.transcribe, modulate.ModulateError))
    if getattr(settings, 'OPENAI_API_KEY', ''):
        engines.append(('OpenAI Whisper', _transcribe_openai, Exception))

    if not engines:
        raise MinutesError(
            'Сервис расшифровки не настроен. Задайте ASSEMBLYAI_API_KEY '
            '(или MODULATE_API_KEY, или OPENAI_API_KEY).'
        )

    for index, (name, run, failure) in enumerate(engines):
        last = index == len(engines) - 1
        try:
            return run(file_field)
        except failure:
            if last:
                raise
            logger.warning(
                '%s transcription failed; falling back to %s.',
                name, engines[index + 1][0], exc_info=True,
            )
    raise MinutesError('Transcription produced nothing.')  # pragma: no cover


def _transcribe_openai(file_field):
    """Transcribe an uploaded audio FieldFile with OpenAI Whisper.

    Files over OpenAI's 25 MB request limit are transcoded to a compact speech
    codec and, if still too large, split into chunks that are transcribed
    separately and stitched back together.
    """
    client = _client()
    filename = file_field.name.rsplit('/', 1)[-1] or 'audio.webm'
    with file_field.open('rb') as fh:
        data = fh.read()

    pieces = _prepare_audio(data, filename)
    logger.info(
        'Transcribing %s (%d MB) in %d piece(s).',
        filename, len(data) // (1024 * 1024), len(pieces),
    )
    texts = []
    for i, (name, blob) in enumerate(pieces, 1):
        logger.info('  transcribing piece %d/%d (%d KB)…',
                    i, len(pieces), len(blob) // 1024)
        # The SDK accepts a (filename, bytes) tuple; it uses the name to infer
        # the audio format. A Django FieldFile is NOT accepted directly.
        resp = client.audio.transcriptions.create(
            model=settings.OPENAI_TRANSCRIBE_MODEL,
            file=(name, blob),
        )
        text = (resp.text or '').strip()
        if text:
            texts.append(text)
    return '\n\n'.join(texts).strip()


# Titles of the drafts the site writes. ``redraft_minutes`` and the amanu
# import look for these prefixes, so change them together.
DRAFT_TITLE_PREFIX = 'ЧЕРНОВИК протокола — '
SUMMARY_TITLE_PREFIX = 'Сводка amanu — '


def draft_title(meeting, prefix=DRAFT_TITLE_PREFIX):
    return f'{prefix}{meeting.title} ({meeting.date:%d.%m.%Y})'


_LANGUAGE_NAMES = {'ru': 'RUSSIAN', 'en': 'ENGLISH'}


def _minutes_language():
    code = (getattr(settings, 'COUNCIL_MINUTES_LANGUAGE', 'ru') or 'ru').lower()[:2]
    return _LANGUAGE_NAMES.get(code, 'RUSSIAN')


def system_prompt(language=None):
    language = language or _minutes_language()
    return (
        'You are a parish secretary preparing the official minutes of an Orthodox '
        'parish council meeting from a raw transcript. The meeting is usually '
        'spoken in Russian (sometimes mixed with English), but you ALWAYS write '
        f'the minutes in clear, professional {language}, translating faithfully '
        'where needed. Keep proper names and parish terms recognizable. Produce '
        'factual minutes; do not invent anything not supported by the transcript.\n\n'
        'The minutes are rendered by a template with specific styling, so you MUST '
        'follow this exact HTML structure:\n'
        '• If the transcript names who attended, OPEN with an attendance block '
        '(omit it entirely if attendance is never mentioned):\n'
        '  <div class="md-attend"><div><h4>Present</h4><p>Name, Name, …</p></div>'
        '<div class="absent"><h4>Absent</h4><p>Name, Name</p></div></div>\n'
        f'  Write the two <h4> labels in {language}. Drop the inner "absent" div '
        'if no absentees are mentioned.\n'
        '• Group the discussion into topical sections. Each section is an <h3> '
        'heading (the template auto-numbers them, do NOT write numbers yourself), '
        "e.g. the rector's report, the financial report, parish life and ministries.\n"
        '• Under each heading put a <ul> of concise <li> points (not long '
        'paragraphs). Begin a bullet with a bold lead-in where natural, e.g. '
        '<li><strong>Topic:</strong> what was said.</li>\n'
        '• Bold key names and parish terms with <strong>.\n'
        'Use ONLY these tags: <div>, <h3>, <h4>, <p>, <ul>, <li>, <strong>. No '
        'inline styles, no other classes than md-attend/absent shown above.'
    )


# Kept for callers that read the prompt as a constant.
SYSTEM_PROMPT = system_prompt('RUSSIAN')


def draft_minutes(transcript, meeting):
    """Return {'body': html, 'decisions': html} drafted from the transcript."""
    client = _client()
    language = _minutes_language()
    user_prompt = (
        f'Meeting: {meeting.title} on {meeting.date}.\n\n'
        f'The transcript below may be in Russian or English. Write the output in {language}.\n'
        'Produce two HTML sections:\n'
        '1) MINUTES: structured per the required format: an optional '
        'attendance block, then topical <h3> sections each with a <ul> of '
        'bullet points. Do NOT use plain <p> paragraphs for the body.\n'
        '2) DECISIONS: a <ul> of concrete decisions, each <li> noting the '
        'responsible person and any deadline if mentioned.\n\n'
        'Return ONLY a JSON object with keys "minutes" and "decisions", each a '
        f'string of {language} HTML.\n\n'
        f'TRANSCRIPT:\n{transcript}'
    )
    resp = client.chat.completions.create(
        model=settings.OPENAI_MODEL,
        messages=[
            {'role': 'system', 'content': system_prompt(language)},
            {'role': 'user', 'content': user_prompt},
        ],
        response_format={'type': 'json_object'},
        temperature=0.2,
    )
    import json
    data = json.loads(resp.choices[0].message.content)
    return {
        'body': data.get('minutes', ''),
        'decisions': data.get('decisions', ''),
    }


def process_recording(recording):
    """Run the full pipeline for one AudioRecording, updating its status and
    creating a draft Protocol. Returns the created Protocol or raises."""
    from .models import Protocol

    recording.status = recording.Status.PROCESSING
    recording.error = ''
    recording.save(update_fields=['status', 'error'])
    try:
        # A recording that already carries its transcript is not transcribed
        # again. That is how an amanu session — which arrives transcribed and
        # usually without any audio at all — is redrafted, and it is also what
        # makes a retry after a failed *drafting* step cost nothing.
        transcript = recording.transcript.strip()
        if not transcript:
            transcript = transcribe(recording.file)
        if not transcript:
            raise MinutesError('Расшифровка вернулась пустой.')
        recording.transcript = transcript
        drafted = draft_minutes(transcript, recording.meeting)

        protocol = Protocol.objects.create(
            meeting=recording.meeting,
            title=draft_title(recording.meeting),
            body=drafted['body'],
            decisions=drafted['decisions'],
            council_only=True,
            is_published=False,  # human reviews before publishing
            created_by=recording.uploaded_by,
        )
        recording.protocol = protocol
        recording.status = recording.Status.DONE
        recording.processed_at = timezone.now()
        recording.save()
        return protocol
    except Exception as exc:  # noqa: BLE001
        logger.exception('Audio processing failed for recording %s', recording.pk)
        recording.status = recording.Status.FAILED
        recording.error = str(exc)[:2000]
        recording.save(update_fields=['status', 'error'])
        raise
