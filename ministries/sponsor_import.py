"""Reading a list of potential sponsors out of a CSV file.

A parish sponsor list is not a database export — it is a spreadsheet somebody
kept by hand, so this module is deliberately forgiving about three things:

1. **The column names.** Russian or English, the headings the parish already
   uses (``Название``, ``Телефон``) or the ones our own CSV export writes, in
   any order. Matching is on a normalised key, so ``E-mail``, ``Email`` and
   ``email`` are one column.

2. **The columns being one out.** A stray comma in a hand-made file shifts
   every value after it by one, so the email lands in the website column and
   the website in the notes. Rather than trust the header alone, every value
   is checked against the *kind* of thing its column wants; anything that
   plainly does not belong (an address in the phone column, an email under
   "Сайт") is set loose and re-placed by what it looks like. This only ever
   moves a value into an empty slot, so a correctly-filled file is untouched.

3. **The first column.** In the parish's own list it holds a row number for
   most of the file and then, part-way down, the name of a section —
   "Локальные", "Партнёры". A number tells us nothing and is dropped; a word
   is the group the sponsor belongs to and is kept.

Nothing here writes to the database on its own: ``parse_sponsor_csv`` reads,
``preview_sponsor_import`` says what would happen, and ``apply_sponsor_import``
does it — upload, preview, confirm — so a person always sees the list before it lands.
"""

import csv
import io
import re

from django.utils.translation import gettext as _

from .models import Sponsor


class SponsorImportError(Exception):
    """The file cannot be read at all — not merely that a row is odd."""


MAX_ROWS = 2000


# ── Columns ──────────────────────────────────────────────────────────────────
# canonical field -> the headings that mean it. Keys are normalised before
# matching (case, spaces and punctuation dropped), so only real synonyms are
# listed here. Our own CSV export's headings are included, so a list exported
# from the sponsor page, edited in Excel, comes back in.

COLUMNS = {
    'name': ['Название', 'Наименование', 'Спонсор', 'Компания', 'Организация',
             'Sponsor', 'Name', 'Company', 'Business', 'Organisation',
             'Organization'],
    'group': ['№', 'N', 'Группа', 'Список', 'Категория списка', 'Раздел',
              'Group', 'List', 'Section'],
    'category': ['Вид', 'Тип', 'Category', 'Kind'],
    'contact_name': ['Контакт', 'Контактное лицо', 'Кто', 'Имя контакта',
                     'Contact', 'Contact name', 'Contact person'],
    'contact_role': ['Должность', 'Роль', 'Role', 'Title', 'Position'],
    'phone': ['Телефон', 'Тел', 'Телефоны', 'Phone', 'Tel', 'Telephone',
              'Mobile', 'Cell'],
    'email': ['Email', 'E-mail', 'Почта', 'Эл. почта', 'Mail'],
    'website': ['Сайт', 'Вебсайт', 'Веб-сайт', 'Website', 'Site', 'Web', 'URL'],
    'address': ['Адрес', 'Address', 'Location'],
    'notes': ['Примечание', 'Примечания', 'Заметки', 'Комментарий',
              'Notes', 'Note', 'Comment', 'Remarks'],
    'level': ['Уровень', 'Level'],
    'in_kind': ['Натурой', 'In kind', 'Goods or services'],
    'benefits': ['Что даём', 'We offer', 'Benefits'],
    'amount_requested': ['Сколько просим', 'Asked for', 'Amount requested'],
    'amount_committed': ['Обещано', 'Promised', 'Amount committed'],
    'amount_received': ['Получено', 'Received', 'Amount received'],
}

# The columns whose values are a kind of thing we can recognise on sight, and
# which are therefore worth checking against their heading.
TYPED_FIELDS = ('email', 'phone', 'website')

TEXT_FIELDS = (
    'name', 'group', 'category', 'contact_name', 'contact_role',
    'address', 'notes', 'level', 'in_kind', 'benefits',
)
MONEY_FIELDS = ('amount_requested', 'amount_committed', 'amount_received')


def _norm(text):
    """Normalise a heading for tolerant matching (case and punctuation go)."""
    return re.sub(r'[^0-9a-zа-яё]+', '', str(text or '').lower())


_HEADING_LOOKUP = {}
for _field, _headings in COLUMNS.items():
    for _heading in _headings:
        _HEADING_LOOKUP.setdefault(_norm(_heading), _field)


# ── What a value looks like ──────────────────────────────────────────────────

_EMAIL_RE = re.compile(r'^[^\s@,;]+@[^\s@,;]+\.[A-Za-z]{2,}$')
_URL_RE = re.compile(
    r'^(https?://)?(www\.)?[0-9a-zA-Z][0-9a-zA-Z\-]*(\.[0-9a-zA-Z\-]+)*'
    r'\.[a-zA-Z]{2,}(/[^\s]*)?$'
)
# A US state abbreviation followed by a ZIP, which is what a pasted address
# almost always ends with.
_ADDRESS_RE = re.compile(r'\b[A-Z]{2}\s+\d{5}(-\d{4})?\b')


def looks_like_email(value):
    """True when the value is one address, or a list of them."""
    parts = [p.strip() for p in re.split(r'[,;/]| и ', value or '') if p.strip()]
    return bool(parts) and all(_EMAIL_RE.match(p) for p in parts)


def looks_like_url(value):
    value = (value or '').strip()
    if not value or '@' in value:
        return False
    return bool(_URL_RE.match(value))


def looks_like_phone(value):
    """True for one phone number or several separated by commas or slashes.

    A phone is digits and punctuation. Letters disqualify it — that is what
    keeps a pasted street address, which is full of digits, out of the phone
    column.
    """
    value = (value or '').strip()
    if not value:
        return False
    if re.search(r'[^\W\d_]', value.replace('x', '').replace('доб', '')):
        return False  # any letter left over
    return len(re.findall(r'\d', value)) >= 7


def looks_like_address(value):
    """True for something shaped like a postal address rather than a remark."""
    value = (value or '').strip()
    if not value or looks_like_phone(value):
        return False
    if _ADDRESS_RE.search(value):
        return True
    # "120 Main Street, Springfield" — a number, a comma and some words.
    return bool(re.match(r'^\d+\s+\S', value) and ',' in value)


_TYPE_CHECK = {
    'email': looks_like_email,
    'website': looks_like_url,
    'phone': looks_like_phone,
}


# ── Guessing the kind of sponsor ─────────────────────────────────────────────
# The parish's list has ninety restaurants in it and no column saying so.
# Leaving every one of them as "Business / shop" would mean a hundred and
# sixty corrections by hand, so the kind is guessed from the name — and shown
# in the preview as a guess, because that is what it is.

# Read in this order: a word that names an eating place settles it outright,
# then the kinds that are what they say they are, then drink merchants (a wine
# market is a shop, not a restaurant), then the softer food words.
CATEGORY_KEYWORDS = [
    (Sponsor.CATEGORY_FOOD, [
        'restaurant', 'cafe', 'café', 'bakery', 'bistro', 'tavern', 'grill',
        'kitchen', 'shawarma', 'steak', 'cuisine', 'pizz', 'catering', 'chef',
        'diner', 'dining', 'ресторан', 'кафе', 'пекарн', 'кухня', 'кулинар',
    ]),
    (Sponsor.CATEGORY_ORGANIZATION, [
        'foundation', 'council', 'association', 'society', 'club', 'church',
        'parish', 'mission', 'chamber', 'community', 'institute',
        'фонд', 'союз', 'ассоциац', 'обществ', 'приход', 'церков',
    ]),
    (Sponsor.CATEGORY_PROFESSIONAL, [
        'insurance', 'dental', 'dentist', 'chiropractic', 'chiro', 'cpa',
        'accounting', 'attorney', 'lawyer', 'legal', 'mortgage', 'loan',
        'medicine', 'medical', 'clinic', 'realty', 'real estate', 'notary',
        'consult', 'финанс', 'страхов', 'юрист', 'стоматолог', 'клиник',
    ]),
    (Sponsor.CATEGORY_MEDIA, [
        'printing', 'print', 'media', 'press', 'photograph', 'radio',
        'newspaper', 'magazine', 'typograph', 'печат', 'типограф', 'реклам',
    ]),
    (Sponsor.CATEGORY_BUSINESS, [
        'wine', 'wines', 'winery', 'spirits', 'beer', 'liquor', 'cellar',
        'вино', 'винн',
    ]),
    (Sponsor.CATEGORY_FOOD, [
        'food', 'deli', 'market', 'grocery', 'cheese', 'bread', 'продукт',
        'еда', 'хлеб',
    ]),
]


def guess_category(name):
    """The kind of sponsor, read off the name alone.

    Deliberately not off the notes: those are prose and mention anything —
    on St Nina's list a note naming a sweet turned a food market into a parish.
    """
    haystack = (name or '').lower()
    for category, keywords in CATEGORY_KEYWORDS:
        if any(_word_in(word, haystack) for word in keywords):
            return category
    return Sponsor.CATEGORY_BUSINESS


def _word_in(keyword, haystack):
    """A keyword matches at the start of a word, not inside one.

    Otherwise "Express" is a printing press and every third business on the
    list is in the media. Russian stems are matched plainly, since a stem is
    the point of writing "ассоциац" rather than "ассоциация".
    """
    if keyword.isascii():
        return re.search(r'\b' + re.escape(keyword), haystack) is not None
    return keyword in haystack


# ── Reading the file ─────────────────────────────────────────────────────────

def _decode(raw):
    """Bytes to text. Excel on a Russian machine still writes cp1251."""
    if isinstance(raw, str):
        return raw
    for encoding in ('utf-8-sig', 'utf-8', 'cp1251', 'latin-1'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SponsorImportError(
        _('Файл не читается как текст. Сохраните его как CSV (UTF-8) и попробуйте снова.'))


def _dialect(sample):
    """Comma, semicolon or tab — Excel picks by the machine's locale."""
    try:
        return csv.Sniffer().sniff(sample, delimiters=',;\t')
    except csv.Error:
        return csv.excel


def _map_headings(heading_row):
    """Column index -> our field name, for the headings we recognise."""
    mapping = {}
    for index, heading in enumerate(heading_row):
        field = _HEADING_LOOKUP.get(_norm(heading))
        if field and field not in mapping.values():
            mapping[index] = field
    return mapping


def _money(value):
    """'$1,500.00' -> Decimal-ready '1500.00'; anything else -> None."""
    digits = re.sub(r'[^\d.,]', '', value or '').replace(',', '')
    if not digits:
        return None
    try:
        return str(round(float(digits), 2))
    except ValueError:
        return None


def _place_loose(candidate, loose):
    """Put values that did not fit their column where they belong.

    Only ever fills something empty, except for an address, which may push a
    remark out of the address column — a value shaped like a street address is
    better evidence than one that is not.
    """
    leftovers = []
    for value in loose:
        if looks_like_email(value) and not candidate['email']:
            candidate['email'] = value
        elif looks_like_phone(value) and not candidate['phone']:
            candidate['phone'] = value
        elif looks_like_url(value) and not candidate['website']:
            candidate['website'] = value
        elif looks_like_address(value):
            if not candidate['address']:
                candidate['address'] = value
            elif not looks_like_address(candidate['address']):
                leftovers.append(candidate['address'])
                candidate['address'] = value
            else:
                leftovers.append(value)
        else:
            leftovers.append(value)
    if leftovers:
        notes = [candidate['notes']] + leftovers
        candidate['notes'] = ' · '.join(n for n in notes if n).strip()


def _row_to_candidate(row, mapping):
    """One CSV row -> a sponsor-shaped dict, or None when there is no name."""
    candidate = {field: '' for field in TEXT_FIELDS + TYPED_FIELDS}
    candidate.update({field: None for field in MONEY_FIELDS})
    loose = []

    for index, value in enumerate(row):
        value = (value or '').strip()
        if not value:
            continue
        field = mapping.get(index)
        if field is None:
            loose.append(value)          # a column we do not know, or a stray
            continue
        if field in MONEY_FIELDS:
            candidate[field] = _money(value)
        elif field in TYPED_FIELDS and not _TYPE_CHECK[field](value):
            loose.append(value)          # not what this column is for
        elif field in TYPED_FIELDS:
            candidate[field] = value
        elif field in ('notes', 'address') and (
            looks_like_email(value) or looks_like_url(value)
        ):
            loose.append(value)          # a bare address or domain, mis-filed
        elif candidate[field]:
            loose.append(value)
        else:
            candidate[field] = value

    # The first column is a row number for most of this file and the name of a
    # section for the rest. A number is worth nothing; a word is the group.
    group = candidate['group'].strip()
    candidate['group'] = '' if re.fullmatch(r'[\d.\s#№-]*', group) else group

    _place_loose(candidate, loose)

    candidate['name'] = candidate['name'].strip()
    if not candidate['name']:
        return None

    if not candidate['category']:
        candidate['category'] = guess_category(candidate['name'])
        candidate['category_guessed'] = True
    else:
        candidate['category'] = _match_choice(
            candidate['category'], Sponsor.CATEGORY_CHOICES,
            Sponsor.CATEGORY_BUSINESS)
        candidate['category_guessed'] = False

    candidate['level'] = _match_choice(
        candidate['level'], Sponsor.LEVEL_CHOICES, Sponsor.LEVEL_UNDECIDED)

    if candidate['website'] and not candidate['website'].startswith('http'):
        candidate['website'] = f'https://{candidate["website"]}'

    return candidate


def _match_choice(value, choices, default):
    """Accept either the stored value or the label a person would type."""
    text = (value or '').strip().lower()
    if not text:
        return default
    for stored, label in choices:
        if text in (stored.lower(), str(label).lower()):
            return stored
    return default


def parse_sponsor_csv(upload):
    """Read an uploaded CSV into sponsor-shaped rows.

    Returns ``{'rows': [...], 'skipped': [...], 'columns': [...]}`` — the rows
    ready to preview, the line numbers of anything unusable with the reason,
    and the columns that were recognised (so the page can say what it read).
    """
    raw = upload.read() if hasattr(upload, 'read') else upload
    text = _decode(raw)
    if not text.strip():
        raise SponsorImportError(_('Файл пустой.'))

    reader = csv.reader(io.StringIO(text), _dialect(text[:4096]))
    try:
        heading_row = next(reader)
    except StopIteration:
        raise SponsorImportError(_('Файл пустой.'))

    mapping = _map_headings(heading_row)
    if 'name' not in mapping.values():
        raise SponsorImportError(
            _('Не найден столбец с названиями. В первой строке нужен заголовок, '
              'который знает импорт, — «Название» или «Sponsor». '
              'Прочитано: {headings}').format(
                headings=', '.join(h.strip() for h in heading_row if h.strip()))
        )

    rows, skipped = [], []
    for line_no, row in enumerate(reader, start=2):
        if len(rows) >= MAX_ROWS:
            skipped.append((line_no, _('файл длиннее, чем можно загрузить за один раз')))
            break
        if not any((cell or '').strip() for cell in row):
            continue
        candidate = _row_to_candidate(row, mapping)
        if candidate is None:
            skipped.append((line_no, _('в строке нет названия')))
            continue
        candidate['line'] = line_no
        rows.append(candidate)

    return {
        'rows': rows,
        'skipped': skipped,
        'columns': [mapping[i] for i in sorted(mapping)],
    }


# ── Preview and apply ────────────────────────────────────────────────────────

def _key(name):
    return re.sub(r'\s+', ' ', (name or '').strip().lower())


def preview_sponsor_import(ministry, rows):
    """Split the parsed rows into what would be added and what is already here.

    Matching is by name within this ministry, which is the only thing a
    hand-kept list reliably carries. A name repeated inside the file itself is
    counted once — that is a typing slip, not two sponsors.
    """
    existing = {
        _key(name): pk for pk, name
        in ministry.sponsors.values_list('pk', 'name')
    }
    new, already, repeats = [], [], []
    seen = set()
    for row in rows:
        key = _key(row['name'])
        if key in existing:
            already.append(row)
        elif key in seen:
            repeats.append(row)
        else:
            seen.add(key)
            new.append(row)
    return {
        'new': new,
        'already': already,
        'repeats': repeats,
        'total': len(rows),
    }


_APPLY_FIELDS = (
    'group', 'category', 'contact_name', 'contact_role', 'phone', 'email',
    'website', 'address', 'notes', 'level', 'in_kind', 'benefits',
    'amount_requested', 'amount_committed', 'amount_received',
)


def _is_blank(sponsor, field, row):
    """Whether this field on an existing sponsor is empty enough to fill in.

    ``category`` and ``level`` always hold something, so "empty" for them means
    the default nobody chose — and a category the importer merely *guessed*
    never displaces one a person is looking at.
    """
    current = getattr(sponsor, field)
    if field == 'category':
        return (current == Sponsor.CATEGORY_BUSINESS
                and not row.get('category_guessed'))
    if field == 'level':
        return current == Sponsor.LEVEL_UNDECIDED
    return current in (None, '')


def apply_sponsor_import(ministry, rows, user=None, fill_blanks=False):
    """Create the sponsors, and optionally fill blanks on ones already here.

    Filling blanks never overwrites: a value already on a sponsor stays, and
    only an empty field takes what the file offers. A leader who wants a
    different phone number types it.
    """
    created = updated = 0
    existing = {_key(s.name): s for s in ministry.sponsors.all()}

    for row in rows:
        key = _key(row['name'])
        sponsor = existing.get(key)
        if sponsor is None:
            fields = {f: (row.get(f) or '') for f in _APPLY_FIELDS
                      if f not in MONEY_FIELDS}
            fields.update({f: row.get(f) for f in MONEY_FIELDS})
            sponsor = Sponsor.objects.create(
                ministry=ministry, name=row['name'], added_by=user, **fields)
            existing[key] = sponsor
            created += 1
        elif fill_blanks:
            changed = []
            for field in _APPLY_FIELDS:
                incoming = row.get(field)
                if not incoming or not _is_blank(sponsor, field, row):
                    continue
                if getattr(sponsor, field) != incoming:
                    setattr(sponsor, field, incoming)
                    changed.append(field)
            if changed:
                sponsor.save(update_fields=changed)
                updated += 1

    return {'created': created, 'updated': updated}
