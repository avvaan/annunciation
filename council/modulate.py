"""Client for Modulate's *Velma Transcribe* speech-to-text API.

Velma Transcribe is tuned for real-world conversations (business meetings,
support calls, social chats) rather than clean studio audio, which is exactly
our council-meeting use case. We use its **batch** endpoint to turn one uploaded
recording into a speaker-labelled transcript:

    POST {MODULATE_API_BASE}/{MODULATE_TRANSCRIBE_PATH}
    header:  X-API-Key: <MODULATE_API_KEY>
    form:    upload_file=@audio, speaker_diarization=true
    response JSON:
        {
          "text": "<full transcript>",
          "duration_ms": 1234567,
          "utterances": [
            {"start_ms": 0, "end_ms": 3200, "speaker": 0,
             "language": "ru", "text": "…"},
            …
          ]
        }

Requires a Modulate API key (``MODULATE_API_KEY``); leave it blank to disable
the feature and fall back to OpenAI Whisper (see ``council.ai_minutes``).

Note: the exact request/response shape is taken from Modulate's published
developer docs. Base URL, endpoint path and the diarization flag are all
settings so they can be adjusted without a code change if Modulate revises the
API.
"""

import logging

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class ModulateError(Exception):
    """Raised for any problem talking to the Modulate API."""


# Batch transcription of a full meeting can take a while server-side, so give it
# a generous ceiling before we give up on the request.
_TRANSCRIBE_TIMEOUT = 900

# Uploads larger than this are transcoded to a compact speech codec first (best
# effort, only if ffmpeg is present) so a long meeting still goes through in one
# request. Modulate accepts long audio; this just keeps the upload sane.
_COMPRESS_OVER_BYTES = 100 * 1024 * 1024


def _speaker_label(speaker):
    """Human-friendly label for a diarized speaker id (0 → "Speaker 0")."""
    text = str(speaker).strip()
    if text.isdigit():
        return f'Speaker {text}'
    return text or 'Speaker'


def format_transcript(payload):
    """Render the Velma JSON response into a readable plain-text transcript.

    When utterances carry speaker labels we emit one ``Speaker N: …`` line per
    utterance so the whole meeting reads as a conversation; otherwise we fall
    back to the flat ``text`` field.
    """
    if not isinstance(payload, dict):
        raise ModulateError('Modulate returned an unexpected response shape.')

    utterances = payload.get('utterances') or []
    lines = []
    for utt in utterances:
        if not isinstance(utt, dict):
            continue
        text = (utt.get('text') or '').strip()
        if not text:
            continue
        speaker = utt.get('speaker')
        if speaker in (None, ''):
            lines.append(text)
        else:
            lines.append(f'{_speaker_label(speaker)}: {text}')

    if lines:
        return '\n'.join(lines).strip()
    return (payload.get('text') or '').strip()


class ModulateClient:
    """Thin wrapper over the Velma Transcribe batch endpoint."""

    def __init__(self, api_key=None, base=None, path=None,
                 timeout=_TRANSCRIBE_TIMEOUT, session=None):
        self.api_key = (
            api_key if api_key is not None
            else getattr(settings, 'MODULATE_API_KEY', '')
        ) or ''
        self.base = (
            base if base is not None
            else getattr(settings, 'MODULATE_API_BASE', '')
        ) or ''
        self.base = self.base.rstrip('/')
        self.path = (
            path if path is not None
            else getattr(settings, 'MODULATE_TRANSCRIBE_PATH', '')
        ) or 'velma-2-stt-batch'
        self.path = self.path.lstrip('/')
        self.timeout = timeout
        self.session = session or requests.Session()

    @property
    def configured(self):
        return bool(self.api_key and self.base)

    @property
    def endpoint(self):
        return f'{self.base}/{self.path}'

    def transcribe_bytes(self, data, filename, *, diarize=True):
        """POST audio bytes to Velma and return the parsed JSON payload."""
        if not self.configured:
            raise ModulateError('MODULATE_API_KEY / MODULATE_API_BASE are not configured.')

        headers = {'X-API-Key': self.api_key}
        files = {'upload_file': (filename, data)}
        form = {'speaker_diarization': 'true' if diarize else 'false'}
        try:
            resp = self.session.post(
                self.endpoint, headers=headers, files=files, data=form,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise ModulateError(f'Could not reach the Modulate API: {exc}') from exc

        if resp.status_code in (401, 403):
            raise ModulateError(
                f'Modulate rejected the request (HTTP {resp.status_code}). '
                'Check MODULATE_API_KEY.'
            )
        if not resp.ok:
            raise ModulateError(
                f'Modulate transcription failed (HTTP {resp.status_code}): '
                f'{resp.text[:500]}'
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise ModulateError('Modulate returned a non-JSON response.') from exc


def _maybe_compress(data, filename):
    """Best-effort transcode of a very large upload to mono Opus.

    Reuses the ffmpeg helpers from ``ai_minutes``. If ffmpeg is unavailable or
    compression doesn't help, we send the original bytes and let Modulate
    decide — no hard failure here.
    """
    if len(data) <= _COMPRESS_OVER_BYTES:
        return data, filename
    from .ai_minutes import _compress, _ffmpeg

    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return data, filename
    compressed = _compress(data, ffmpeg)
    if compressed and len(compressed) < len(data):
        logger.info(
            'Compressed recording for Modulate: %d MB → %d MB.',
            len(data) // (1024 * 1024), len(compressed) // (1024 * 1024),
        )
        return compressed, 'audio.ogg'
    return data, filename


def transcribe(file_field, *, diarize=None):
    """Return the transcript text for an uploaded audio FieldFile via Modulate."""
    client = ModulateClient()
    if not client.configured:
        raise ModulateError('MODULATE_API_KEY is not configured.')

    if diarize is None:
        diarize = bool(getattr(settings, 'MODULATE_SPEAKER_DIARIZATION', True))

    filename = file_field.name.rsplit('/', 1)[-1] or 'audio.webm'
    with file_field.open('rb') as fh:
        data = fh.read()
    if not data:
        raise ModulateError('The recording is empty.')

    data, filename = _maybe_compress(data, filename)
    logger.info('Transcribing %s (%d MB) via Modulate Velma…',
                filename, len(data) // (1024 * 1024))
    payload = client.transcribe_bytes(data, filename, diarize=diarize)
    transcript = format_transcript(payload)
    if not transcript:
        raise ModulateError('Modulate returned an empty transcript.')
    return transcript
