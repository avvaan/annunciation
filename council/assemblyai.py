"""Client for AssemblyAI's speech-to-text API.

AssemblyAI is the recogniser the parish uses for meeting audio. It handles
Russian properly, punctuates, and — the part that matters for a council
meeting round one table — does real **speaker diarisation**, so a recording
with eight people comes back as eight speakers rather than one wall of text.

Three calls, all under ``https://api.assemblyai.com/v2``, with the key in a
plain ``authorization`` header (no ``Bearer``):

    POST /upload           raw bytes  →  {"upload_url": "..."}
    POST /transcript       {"audio_url": ..., "speaker_labels": true, ...}
                                      →  {"id": "..."}
    GET  /transcript/<id>             →  {"status": "queued|processing|
                                           completed|error", "text": ...,
                                           "utterances": [{"speaker": "A",
                                             "text": ..., "start": ms,
                                             "end": ms}, ...]}

Transcription is asynchronous: the third call is polled until the status
turns ``completed``.

**Language is expected, never pinned.** ``language_code`` is a hard pin, and a
pin on the wrong language is where this API returns fluent phonetic nonsense
instead of failing — a council meeting that happens to be held in English
would come back as Russian-shaped gibberish. So we pass
``language_detection`` with the languages we *expect* (Russian and English by
default) and let the model decide which one it actually heard. That rule is
borrowed from amanu (github.com/gsamat/amanu), which the parish uses to record
meetings on a Mac and which talks to the same API — see ``AMANU.md``.

Requires ``ASSEMBLYAI_API_KEY``; leave it blank and ``council.ai_minutes``
falls through to Modulate, then to OpenAI Whisper.
"""

import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class AssemblyAIError(Exception):
    """Raised for any problem talking to the AssemblyAI API."""


_API_BASE = 'https://api.assemblyai.com/v2'
# One HTTP request. The upload of an hour-long meeting is the long one.
_REQUEST_TIMEOUT = 900
# How often to ask whether a submitted transcript is finished, and for how
# long to keep asking. A three-hour ceiling is well past any parish meeting;
# it exists so a job lost on the far side fails loudly rather than never.
_POLL_INTERVAL = 10
_POLL_TIMEOUT = 3 * 3600
# Uploads larger than this are transcoded to a compact speech codec first
# (best effort, only if ffmpeg is present). AssemblyAI accepts long audio;
# this only keeps the upload itself sane over a parish broadband line.
_COMPRESS_OVER_BYTES = 100 * 1024 * 1024


def expected_languages(primary=None):
    """The languages a meeting may be held in, most likely one first.

    English rides along with whatever else is chosen, because it is the second
    language of every meeting in this parish that has one. Choosing English
    alone means English alone — there is nothing to add to it.
    """
    raw = primary if primary is not None else getattr(
        settings, 'ASSEMBLYAI_LANGUAGES', 'ru,en')
    codes = [c.strip().lower() for c in str(raw).split(',') if c.strip()]
    if not codes:
        return []
    if codes == ['en']:
        return ['en']
    if 'en' not in codes:
        codes.append('en')
    return codes


def request_body(audio_url, *, languages=None, speech_model=None,
                 multichannel=False):
    """The paid API boundary as plain JSON, kept pure so a test can pin it."""
    body = {
        'audio_url': audio_url,
        'speaker_labels': True,
        'punctuate': True,
        'format_text': True,
        'language_detection': True,
    }
    codes = expected_languages() if languages is None else list(languages)
    if codes:
        body['language_detection_options'] = {
            'expected_languages': codes,
            'fallback_language': codes[0],
        }
    if speech_model:
        body['speech_model'] = speech_model
    if multichannel:
        # With multichannel each channel is diarised on its own, so a
        # speakers_expected hint would apply per channel and is left unset.
        body['multichannel'] = True
    return body


def _speaker_label(speaker):
    """Human-friendly label for a diarised speaker ("A" → "Speaker A")."""
    text = str(speaker).strip()
    if not text:
        return 'Speaker'
    if text.lower().startswith('speaker'):
        return text
    return f'Speaker {text}'


def format_transcript(payload):
    """Render the API's answer as a readable, speaker-labelled transcript.

    ``utterances`` is the diarised view; ``text`` is the flat fallback for a
    recording in which diarisation found nothing to split.
    """
    if not isinstance(payload, dict):
        raise AssemblyAIError('AssemblyAI returned an unexpected response shape.')

    lines = []
    for utt in payload.get('utterances') or []:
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


class AssemblyAIClient:
    """Thin wrapper over upload → submit → poll."""

    def __init__(self, api_key=None, base=None, timeout=_REQUEST_TIMEOUT,
                 session=None, poll_interval=_POLL_INTERVAL,
                 poll_timeout=_POLL_TIMEOUT):
        self.api_key = (
            api_key if api_key is not None
            else getattr(settings, 'ASSEMBLYAI_API_KEY', '')
        ) or ''
        self.base = (base or _API_BASE).rstrip('/')
        self.timeout = timeout
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.session = session or requests.Session()

    @property
    def configured(self):
        return bool(self.api_key)

    @property
    def _headers(self):
        return {'authorization': self.api_key}

    def _check(self, resp, what):
        if resp.status_code in (401, 403):
            raise AssemblyAIError(
                f'AssemblyAI rejected the {what} (HTTP {resp.status_code}). '
                'Check ASSEMBLYAI_API_KEY.'
            )
        if not resp.ok:
            raise AssemblyAIError(
                f'AssemblyAI {what} failed (HTTP {resp.status_code}): '
                f'{resp.text[:500]}'
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise AssemblyAIError(
                f'AssemblyAI returned a non-JSON response to the {what}.'
            ) from exc

    def upload(self, data):
        """Push audio bytes to AssemblyAI's storage; return the URL to use."""
        if not self.configured:
            raise AssemblyAIError('ASSEMBLYAI_API_KEY is not configured.')
        headers = dict(self._headers)
        headers['content-type'] = 'application/octet-stream'
        try:
            resp = self.session.post(
                f'{self.base}/upload', headers=headers, data=data,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AssemblyAIError(f'Could not reach AssemblyAI: {exc}') from exc
        url = self._check(resp, 'upload').get('upload_url')
        if not url:
            raise AssemblyAIError('AssemblyAI accepted the upload but named no URL.')
        return url

    def submit(self, audio_url, **kwargs):
        """Ask for a transcript of an uploaded file; return its job id."""
        body = request_body(audio_url, **kwargs)
        try:
            resp = self.session.post(
                f'{self.base}/transcript', headers=self._headers, json=body,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AssemblyAIError(f'Could not reach AssemblyAI: {exc}') from exc
        job = self._check(resp, 'transcript request').get('id')
        if not job:
            raise AssemblyAIError('AssemblyAI accepted the request but named no id.')
        return job

    def poll(self, job_id, sleep=time.sleep):
        """Wait for one job to finish; return the completed payload."""
        deadline = time.monotonic() + self.poll_timeout
        while True:
            try:
                resp = self.session.get(
                    f'{self.base}/transcript/{job_id}', headers=self._headers,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise AssemblyAIError(f'Could not reach AssemblyAI: {exc}') from exc
            payload = self._check(resp, 'transcript poll')
            status = (payload.get('status') or '').lower()
            if status == 'completed':
                return payload
            if status == 'error':
                raise AssemblyAIError(
                    'AssemblyAI could not transcribe the recording: '
                    f'{payload.get("error") or "no reason given"}'
                )
            if time.monotonic() >= deadline:
                hours = self.poll_timeout // 3600
                raise AssemblyAIError(
                    f'AssemblyAI did not finish the transcript within {hours}h.'
                )
            sleep(self.poll_interval)

    def transcribe_bytes(self, data, *, sleep=time.sleep, **kwargs):
        """Upload, submit and poll in one go; return the completed payload."""
        return self.poll(self.submit(self.upload(data), **kwargs), sleep=sleep)


def _maybe_compress(data, filename):
    """Best-effort transcode of a very large upload to mono Opus.

    Reuses the ffmpeg helpers in ``ai_minutes``. If ffmpeg is unavailable or
    compression does not help, the original bytes go up — no hard failure.
    """
    if len(data) <= _COMPRESS_OVER_BYTES:
        return data, filename
    from .ai_minutes import _compress, _ffmpeg

    if not _ffmpeg():
        return data, filename
    compressed = _compress(data, _ffmpeg())
    if compressed and len(compressed) < len(data):
        logger.info(
            'Compressed recording for AssemblyAI: %d MB → %d MB.',
            len(data) // (1024 * 1024), len(compressed) // (1024 * 1024),
        )
        return compressed, 'audio.ogg'
    return data, filename


def transcribe(file_field):
    """Return the transcript text for an uploaded audio FieldFile."""
    client = AssemblyAIClient()
    if not client.configured:
        raise AssemblyAIError('ASSEMBLYAI_API_KEY is not configured.')

    filename = file_field.name.rsplit('/', 1)[-1] or 'audio.webm'
    with file_field.open('rb') as fh:
        data = fh.read()
    if not data:
        raise AssemblyAIError('The recording is empty.')

    data, filename = _maybe_compress(data, filename)
    logger.info('Transcribing %s (%d MB) via AssemblyAI…',
                filename, len(data) // (1024 * 1024))
    payload = client.transcribe_bytes(
        data, speech_model=getattr(settings, 'ASSEMBLYAI_SPEECH_MODEL', '') or None,
    )
    transcript = format_transcript(payload)
    if not transcript:
        raise AssemblyAIError('AssemblyAI returned no speech.')
    return transcript
