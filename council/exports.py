"""Plain-text exports for meeting recordings.

Two downloadable files come out of one recording:

1. **Full transcript** — the raw text of the whole meeting, as returned by the
   transcription API (``AudioRecording.transcript``). Served verbatim.
2. **Protocol** — the minutes (``Protocol.body`` + ``Protocol.decisions``),
   typed as plain text or drafted by the AI as simple HTML, flattened here to
   readable plain text.
"""

import re
from html import unescape

from django.utils.html import strip_tags


def html_to_text(html):
    """Flatten a fragment of protocol HTML (or plain text) to readable text.

    Block boundaries become line breaks and list items become bulleted lines so
    the exported protocol keeps its structure without any markup.
    """
    if not html:
        return ''
    text = html
    text = re.sub(r'(?i)<br\s*/?>', '\n', text)
    text = re.sub(r'(?i)<li[^>]*>', '\n  • ', text)
    text = re.sub(r'(?i)<h[1-6][^>]*>', '\n\n', text)
    text = re.sub(r'(?i)</(p|div|h[1-6]|ul|ol|li|tr|table)>', '\n', text)
    text = strip_tags(text)
    text = unescape(text)
    # Tidy whitespace: trailing spaces before newlines, and runs of blank lines.
    text = re.sub(r'[ \t]+\n', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _parish_name():
    try:
        from core.models import SiteSettings
        return SiteSettings.get_solo().parish_name
    except Exception:  # noqa: BLE001 — a missing table must not break a download
        return ''


def protocol_to_text(protocol):
    """Render a Protocol as a self-contained plain-text document."""
    meeting = getattr(protocol, 'meeting', None)
    parish = _parish_name()
    lines = [f'{parish} — Приходской совет' if parish else 'Приходской совет', '']
    lines.append(protocol.title)
    if meeting and getattr(meeting, 'date', None):
        lines.append(meeting.date.strftime('%d.%m.%Y'))
    elif getattr(protocol, 'created_at', None):
        lines.append(protocol.created_at.strftime('%d.%m.%Y'))
    lines.append('')

    body = html_to_text(protocol.body)
    if body:
        lines.append(body)

    decisions = html_to_text(protocol.decisions)
    if decisions:
        lines.append('')
        lines.append('РЕШЕНИЯ')
        lines.append(decisions)

    return '\n'.join(lines).strip() + '\n'
