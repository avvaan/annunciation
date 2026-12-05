"""AI helpers for Sunday sermon preparation."""

from django.conf import settings


class SermonAIError(Exception):
    pass


def _client():
    if not settings.ANTHROPIC_API_KEY:
        raise SermonAIError('ANTHROPIC_API_KEY не задан — помощник ИИ выключен.')
    try:
        import anthropic
    except ImportError as exc:  # pragma: no cover
        raise SermonAIError('Пакет anthropic не установлен.') from exc
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)


SYSTEM = (
    'You help an Orthodox Christian priest prepare for a Sunday homily. '
    'Write in Russian. Be theologically careful, pastoral, concise, and '
    'rooted in the Scripture reading. Do not write a full sermon. Give usable '
    'homiletic ideas, emphases, and possible applications for parish life. '
    'Avoid speculative claims, politics, clichés, and moralizing detached '
    'from Christ and the life of the Church. Output plain text only.'
)


def _reading_context(reading_text, reading_reference='', reading_label='Евангелие',
                     feast='', epistle='', gospel=''):
    return (
        f'Воскресенье / праздник: {feast or "не указано"}\n'
        f'Апостол: {epistle or "не указан"}\n'
        f'Евангелие: {gospel or "не указано"}\n'
        f'Чтение для разбора: {reading_label} '
        f'{reading_reference or "не указано"}\n\n'
        f'Текст чтения ({reading_label}):\n'
        f'{reading_text.strip()[:12000]}\n\n'
    )


def _history_lines(history):
    turns = []
    for item in (history or [])[-10:]:
        role = item.get('role')
        content = (item.get('content') or '').strip()
        if role in {'user', 'assistant'} and content:
            turns.append(f'{role}: {content[:2500]}')
    return '\n'.join(turns) or 'пока пусто'


def _response_text(resp):
    text = ''.join(getattr(block, 'text', '') for block in resp.content
                   if getattr(block, 'type', '') == 'text').strip()
    if not text:
        raise SermonAIError('Модель вернула пустой ответ.')
    return text


def sermon_ideas(reading_text, reading_reference='', reading_label='Евангелие',
                 feast='', epistle='', gospel='', max_tokens=1800):
    if not reading_text.strip():
        raise SermonAIError(f'Нет текста чтения ({reading_label}).')

    user = _reading_context(
        reading_text, reading_reference=reading_reference,
        reading_label=reading_label, feast=feast, epistle=epistle,
        gospel=gospel,
    ) + (
        'Дай на русском языке идеи для воскресной проповеди:\n'
        '- 5-7 основных мыслей и акцентов;\n'
        '- как связать текст с жизнью прихода;\n'
        '- одну возможную вступительную мысль;\n'
        '- 2-3 вопроса для внутреннего размышления.\n'
        'Не пиши полную проповедь, только подготовительные тезисы.'
    )
    resp = _client().messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM,
        messages=[{'role': 'user', 'content': user}],
    )
    return _response_text(resp)


def sermon_followup(reading_text, question, history=None, reading_reference='',
                    reading_label='Евангелие', feast='', epistle='', gospel='',
                    max_tokens=1400):
    if not reading_text.strip():
        raise SermonAIError(f'Нет текста чтения ({reading_label}).')
    if not question.strip():
        raise SermonAIError('Введите вопрос.')

    user = _reading_context(
        reading_text, reading_reference=reading_reference,
        reading_label=reading_label, feast=feast, epistle=epistle,
        gospel=gospel,
    ) + (
        'Это продолжение подготовки к воскресной проповеди. '
        'Учитывай предыдущий разговор, но отвечай только на новый вопрос. '
        'Не пиши полную проповедь; дай пастырские мысли, возможные акценты '
        'и осторожные формулировки.\n\n'
        f'Предыдущий разговор:\n{_history_lines(history)}\n\n'
        f'Новый вопрос священника:\n{question.strip()[:3000]}'
    )
    resp = _client().messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM,
        messages=[{'role': 'user', 'content': user}],
    )
    return _response_text(resp)


def sermon_summary(reading_text, history=None, reading_reference='',
                   reading_label='Евангелие', feast='', epistle='', gospel='',
                   max_tokens=900):
    if not reading_text.strip():
        raise SermonAIError(f'Нет текста чтения ({reading_label}).')

    user = _reading_context(
        reading_text, reading_reference=reading_reference,
        reading_label=reading_label, feast=feast, epistle=epistle,
        gospel=gospel,
    ) + (
        'Сделай краткое summary текущей подготовки к проповеди на русском языке. '
        'Опирайся на чтение и на разговор ниже. Дай:\n'
        '- главную тему в 1 предложении;\n'
        '- 4-6 ключевых тезисов;\n'
        '- 2 пастырских акцента для прихода;\n'
        '- одну короткую фразу, которую можно вынести в начало.\n\n'
        f'Разговор подготовки:\n{_history_lines(history)}'
    )
    resp = _client().messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM,
        messages=[{'role': 'user', 'content': user}],
    )
    return _response_text(resp)


def sermon_blog_from_summary(reading_text, summary, reading_reference='',
                             reading_label='Евангелие', feast='', epistle='',
                             gospel='', max_tokens=1800):
    if not reading_text.strip():
        raise SermonAIError(f'Нет текста чтения ({reading_label}).')
    if not summary.strip():
        raise SermonAIError('Сначала составьте краткое резюме.')

    user = _reading_context(
        reading_text, reading_reference=reading_reference,
        reading_label=reading_label, feast=feast, epistle=epistle,
        gospel=gospel,
    ) + (
        'На основе этого summary подготовь черновик приходского blog post '
        'на русском языке. Тон: теплый, церковный, понятный прихожанам, без '
        'политики и без длинной академической экзегезы. Сделай:\n'
        '- заголовок;\n'
        '- короткое вступление;\n'
        '- 4-6 абзацев основного текста;\n'
        '- мягкое практическое завершение.\n\n'
        f'Summary:\n{summary.strip()[:5000]}'
    )
    resp = _client().messages.create(
        model=settings.ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        system=SYSTEM,
        messages=[{'role': 'user', 'content': user}],
    )
    return _response_text(resp)
