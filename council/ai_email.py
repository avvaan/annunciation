"""AI help for group mailings: write an e-mail from a short instruction,
polish a draft, and recap the last protocol for a meeting reminder.

Anthropic only, and only when ``ANTHROPIC_API_KEY`` is set; the mailing page
hides nothing without it, the buttons simply answer with an error message.
"""

import logging
import re

from django.conf import settings

logger = logging.getLogger(__name__)


class EmailAIError(Exception):
    pass


def _client():
    if not settings.ANTHROPIC_API_KEY:
        raise EmailAIError('ANTHROPIC_API_KEY не задан — помощник ИИ выключен.')
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover
        raise EmailAIError('Пакет anthropic не установлен.') from exc
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)


def _parish_name():
    try:
        from core.models import SiteSettings
        return SiteSettings.get_solo().parish_name
    except Exception:  # noqa: BLE001
        return 'православный приход'


def voice():
    """Shared persona: a warm, plain Orthodox parish voice, in Russian."""
    return (
        'You write e-mails on behalf of the clergy and leadership of '
        f'{_parish_name()}, an Orthodox Christian parish. Write in warm, clear, '
        'respectful RUSSIAN suitable for a parish e-mail, with a gentle Orthodox '
        'Christian tone but without being florid. If the instructions are '
        'written in another language, still answer in Russian unless they ask '
        'for that language explicitly. Output the EMAIL BODY ONLY as plain '
        'text: no subject line, no markdown, no bracketed placeholders. Open '
        'with a simple greeting and close with "Во Христе," followed by the '
        "sender's name when one is provided."
    )


def _run(system, user, max_tokens=1200):
    client = _client()
    resp = client.messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{'role': 'user', 'content': user}],
    )
    text = ''.join(
        getattr(b, 'text', '') for b in resp.content if getattr(b, 'type', '') == 'text'
    ).strip()
    if not text:
        raise EmailAIError('Модель вернула пустой ответ.')
    return text


def write_email(prompt, audience_label='', sender_name=''):
    """Draft a full e-mail from a short instruction."""
    user = (
        f'Audience: {audience_label or "the parish"}.\n'
        'Sender (sign the e-mail with this name): '
        f'{sender_name or "the parish leadership"}.\n\n'
        f'Write the e-mail according to these instructions:\n{prompt.strip()}'
    )
    return _run(voice(), user)


def improve_email(draft, audience_label='', sender_name=''):
    """Proofread and polish a draft the user wrote, without changing facts."""
    system = voice() + (
        ' You are improving a DRAFT the sender already wrote. Keep the language '
        'of the draft. Fix grammar, spelling and punctuation, and improve '
        'clarity and flow, but preserve the meaning and every specific fact '
        '(dates, times, names, places, amounts) exactly. Do not invent or add '
        'new information.'
    )
    user = (
        f'Audience: {audience_label or "the parish"}. '
        f'Sender: {sender_name or "the parish leadership"}.\n\n'
        f'Improve this draft and return only the corrected e-mail body:\n\n{draft.strip()}'
    )
    return _run(system, user)


def _html_to_text(html):
    text = re.sub(r'<(br|/p|/li|/div)\s*/?>', '\n', html or '', flags=re.I)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'[ \t]+', ' ', text)
    return re.sub(r'\n\s*\n\s*', '\n\n', text).strip()


def summarize_protocol(protocol, max_tokens=400):
    """A short plain-text recap of a meeting's minutes, for a reminder e-mail."""
    source = _html_to_text((protocol.body or '') + '\n' + (protocol.decisions or ''))
    if not source:
        return ''
    system = (
        'You summarize Orthodox parish council meeting minutes into a short '
        'recap of 2-4 sentences in RUSSIAN for a reminder e-mail to council '
        'members. Output plain text only: no heading, no bullet points.'
    )
    return _run(system, f'Summarize the previous meeting:\n\n{source[:6000]}',
                max_tokens=max_tokens)
