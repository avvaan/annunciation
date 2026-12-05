import datetime
import re
import warnings

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.db import transaction
from django.utils import timezone as djtz
from django.utils.text import slugify

from .models import GROUP_PARISHIONER, MembershipRequest, ParishProfile


# No shared default password: imported accounts get an unusable password
# unless one is given explicitly (``--password`` / the admin form), and sign in
# after a password reset.
DEFAULT_PASSWORD = None

PROFILE_TEXT = {
    'Middle Name': 'middle_name', 'Nickname': 'nickname', 'Gender': 'gender',
    'Marital Status': 'marital_status', 'Mobile Phone': 'mobile_phone',
    'Home Phone': 'home_phone', 'Facebook': 'facebook',
    'Education Level': 'education_level', 'School': 'school',
    'Qualification': 'qualification', 'Grade': 'grade', 'Employer': 'employer',
    'Job Title': 'job_title', 'Talents And Hobbies': 'talents_and_hobbies',
    'Address Line': 'address_line', 'City': 'city', 'State': 'state',
    'ZIP Code': 'zip_code', 'Notes': 'notes', 'Group Name': 'group_name',
    'Family Id': 'family_id', 'Family Role': 'family_role',
}
PROFILE_DATES = {
    'Anniversary': 'anniversary', 'Engagement Date': 'engagement_date',
    'Birthdate': 'birthdate', 'Join Date': 'join_date',
    'Baptism Date': 'baptism_date',
}
REQUIRED_COLUMNS = ['First Name', 'Last Name', 'Email', 'Person Id']

# Every canonical column we read (the xlsx export headers).
ALL_HEADERS = (
    REQUIRED_COLUMNS
    + list(PROFILE_TEXT)
    + list(PROFILE_DATES)
    + ['Age', 'Update Date']
)

# The ChMeetings *API* returns the same information under slightly different
# key names than the spreadsheet export (camelCase, no spaces, or synonyms).
# Keys are normalised (lower-case, alphanumerics only) before matching, so
# "First Name" / "FirstName" / "first_name" already collapse together — this
# table only lists the genuinely different synonyms.
HEADER_ALIASES = {
    'Person Id': ['Id', 'PersonID'],
    'Email': ['EmailAddress', 'PrimaryEmail'],
    'Mobile Phone': ['Mobile', 'Cell', 'CellPhone', 'Phone', 'PhoneNumber'],
    'Home Phone': ['Landline'],
    'Address Line': ['Address', 'AddressLine1', 'Street', 'StreetAddress'],
    'ZIP Code': ['Zip', 'PostalCode', 'Postcode'],
    'Birthdate': ['DateOfBirth', 'DOB', 'BirthDay'],
    'Marital Status': ['Marital'],
    'Group Name': ['Group', 'Groups'],
    'Family Role': ['Role'],
}


class PeopleImportError(Exception):
    pass


def _norm(text):
    """Normalise a header/key for tolerant matching (drops case & separators)."""
    return re.sub(r'[^a-z0-9]+', '', str(text or '').lower())


# canonical header -> ordered list of normalised keys to try when reading a dict
_HEADER_LOOKUP = {
    header: [_norm(header)] + [_norm(a) for a in HEADER_ALIASES.get(header, [])]
    for header in ALL_HEADERS
}


# ChMeetings fills empty person fields with the literal "Unknown" (and a few
# other placeholders). Treat those as no-value so they don't overwrite real
# data or show up as spurious "changes".
_PLACEHOLDER_VALUES = {'unknown', 'n/a', 'none', 'null'}


def _text(value):
    if value is None:
        return ''
    text = str(value).strip()
    if text.lower() in _PLACEHOLDER_VALUES:
        return ''
    return text


def _date(value):
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if value:
        for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d', '%m/%d/%Y'):
            try:
                return datetime.datetime.strptime(str(value).strip(), fmt).date()
            except ValueError:
                continue
    return None


def _datetime(value):
    if isinstance(value, datetime.datetime):
        dt = value
    else:
        d = _date(value)
        dt = datetime.datetime(d.year, d.month, d.day) if d else None
    if dt and settings.USE_TZ and djtz.is_naive(dt):
        dt = djtz.make_aware(dt, djtz.get_current_timezone())
    return dt


def _iso_date(value):
    parsed = _date(value)
    return parsed.isoformat() if parsed else ''


def _iso_datetime(value):
    parsed = _datetime(value)
    return parsed.isoformat() if parsed else ''


def _parse_iso_date(value):
    if not value:
        return None
    return datetime.date.fromisoformat(value)


def _parse_iso_datetime(value):
    if not value:
        return None
    return datetime.datetime.fromisoformat(value)


def _username(email, first, last, person_id, taken):
    base = email or slugify(f'{first} {last}') or f'user{person_id}' or 'user'
    candidate = base[:150]
    if candidate in taken:
        candidate = f'{base[:130]}.{person_id}'[:150]
    n = 2
    while candidate in taken:
        candidate = f'{base[:140]}.{n}'[:150]
        n += 1
    return candidate


def _load_rows(source):
    try:
        import openpyxl
    except ImportError as exc:
        raise PeopleImportError('Нужен пакет openpyxl (pip install -r requirements.txt).') from exc

    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        raise PeopleImportError('Таблица пуста.')
    headers = [(_text(h) or None) for h in rows[0]]
    idx = {h: i for i, h in enumerate(headers) if h}
    missing = [column for column in REQUIRED_COLUMNS if column not in idx]
    if missing:
        raise PeopleImportError(f'Не хватает столбцов: {", ".join(missing)}')
    return rows[1:], idx


def _cell(row, idx, header):
    i = idx.get(header)
    return row[i] if i is not None and i < len(row) else None


def _build_candidate(get):
    """Build a candidate dict from a ``get(header)`` accessor.

    ``get`` returns the raw value for a canonical header name (e.g.
    ``get('First Name')``). Shared by the spreadsheet and API code paths.
    """
    profile = {}
    for header, field in PROFILE_TEXT.items():
        profile[field] = _text(get(header))[:1000]
    for header, field in PROFILE_DATES.items():
        profile[field] = _iso_date(get(header))
    age = get('Age')
    try:
        profile['age'] = int(age) if age not in (None, '') else None
    except (TypeError, ValueError):
        profile['age'] = None
    profile['update_date'] = _iso_datetime(get('Update Date'))

    return {
        'person_id': _text(get('Person Id')),
        'first_name': _text(get('First Name')),
        'last_name': _text(get('Last Name')),
        'email': _text(get('Email')).lower(),
        'profile': profile,
    }


def _candidate_from_row(row, idx):
    return _build_candidate(lambda header: _cell(row, idx, header))


def candidate_from_record(record):
    """Build a candidate dict from a raw ChMeetings API person object.

    Keys are matched case/separator-insensitively with a handful of aliases
    (see ``HEADER_ALIASES``), so the mapping survives the small naming
    differences between the API JSON and the spreadsheet export.
    """
    lookup = {}
    for key, value in record.items():
        lookup.setdefault(_norm(key), value)

    # ChMeetings returns the address as a nested object (or a list of them):
    #   {"country": "...", "state": "...", "city": "...",
    #    "address_line": "...", "zip_code": "..."}
    # Flatten its sub-fields so City/State/ZIP/Address Line read individually
    # instead of stringifying the whole dict into address_line.
    for addr_key in ('address', 'addresses', 'homeaddress', 'primaryaddress', 'mailingaddress'):
        addr = lookup.get(addr_key)
        if isinstance(addr, list):
            addr = next((a for a in addr if isinstance(a, dict)), None)
        if isinstance(addr, dict):
            for sub_key, sub_value in addr.items():
                lookup[_norm(sub_key)] = sub_value
            break

    def get(header):
        for norm_key in _HEADER_LOOKUP.get(header, [_norm(header)]):
            if norm_key in lookup:
                return lookup[norm_key]
        return None

    return _build_candidate(get)


def preview_people_import(source):
    rows, idx = _load_rows(source)
    existing_person_ids = set(
        ParishProfile.objects.exclude(person_id='').values_list('person_id', flat=True)
    )
    existing_emails = {
        email.lower()
        for email in User.objects.exclude(email='').values_list('email', flat=True)
    }
    seen_person_ids = set()
    seen_emails = set()
    new_people = []
    skipped = {
        'blank': 0,
        'already_imported': 0,
        'email_exists': 0,
        'duplicate_in_file': 0,
    }

    for row in rows:
        candidate = _candidate_from_row(row, idx)
        person_id = candidate['person_id']
        email = candidate['email']
        if not (candidate['first_name'] or candidate['last_name'] or email):
            skipped['blank'] += 1
            continue
        if person_id and person_id in existing_person_ids:
            skipped['already_imported'] += 1
            continue
        if email and email in existing_emails:
            skipped['email_exists'] += 1
            continue
        if (person_id and person_id in seen_person_ids) or (email and email in seen_emails):
            skipped['duplicate_in_file'] += 1
            continue
        if person_id:
            seen_person_ids.add(person_id)
        if email:
            seen_emails.add(email)
        new_people.append(candidate)

    return {
        'new_people': new_people,
        'skipped': skipped,
        'total_rows': len(rows),
    }


def create_people_from_candidates(candidates, password=DEFAULT_PASSWORD, add_group=None):
    taken = set(User.objects.values_list('username', flat=True))
    group = Group.objects.get_or_create(name=add_group)[0] if add_group else None
    created = skipped_dup = skipped_email = skipped_blank = 0

    for candidate in candidates:
        person_id = candidate.get('person_id', '')
        first = candidate.get('first_name', '')
        last = candidate.get('last_name', '')
        email = candidate.get('email', '').lower()

        if not (first or last or email):
            skipped_blank += 1
            continue
        if person_id and ParishProfile.objects.filter(person_id=person_id).exists():
            skipped_dup += 1
            continue
        if email and User.objects.filter(email__iexact=email).exists():
            skipped_email += 1
            continue

        username = _username(email, first, last, person_id, taken)
        taken.add(username)

        with transaction.atomic():
            user = User.objects.create(
                username=username,
                first_name=first[:150],
                last_name=last[:150],
                email=email,
                is_active=True,
            )
            if password:
                user.set_password(password)
            else:
                user.set_unusable_password()
            user.save(update_fields=['password'])

            profile = ParishProfile(user=user, person_id=person_id)
            profile_data = candidate.get('profile', {})
            for field in PROFILE_TEXT.values():
                setattr(profile, field, profile_data.get(field, '')[:1000])
            for field in PROFILE_DATES.values():
                setattr(profile, field, _parse_iso_date(profile_data.get(field)))
            profile.age = profile_data.get('age')
            profile.update_date = _parse_iso_datetime(profile_data.get('update_date'))
            profile.save()
            if add_group == GROUP_PARISHIONER:
                # Portal groups follow the membership request (see
                # models.sync_portal_groups), so access goes through one.
                MembershipRequest.objects.create(
                    user=user,
                    phone=(profile.mobile_phone or profile.home_phone)[:30],
                    note='Импорт из ChMeetings',
                    status=MembershipRequest.Status.APPROVED,
                    approved_at=djtz.now(),
                )
            elif group:
                user.groups.add(group)
        created += 1

    return {
        'created': created,
        'already_imported': skipped_dup,
        'email_exists': skipped_email,
        'blank': skipped_blank,
    }


# ---------------------------------------------------------------------------
# Live sync (ChMeetings API): classify New / Changed / Unchanged and apply.
# An incoming *blank* value never overwrites an existing non-empty one — the
# API is treated as "fill in / correct", not "wipe".
# ---------------------------------------------------------------------------

def _profile_for(user):
    try:
        return user.parish_profile
    except ParishProfile.DoesNotExist:
        return None


def _label(field):
    return field.replace('_', ' ').capitalize()


def diff_candidate(candidate, user, profile):
    """Return the list of field changes the candidate would apply.

    Each change is ``{'target': 'user'|'profile', 'field', 'label',
    'old', 'new'}``. Blank incoming values are ignored.
    """
    changes = []

    def consider(target, field, label, new_value, old_value):
        new_value = '' if new_value is None else new_value
        old_value = '' if old_value is None else old_value
        if new_value != '' and new_value != old_value:
            changes.append({'target': target, 'field': field, 'label': label,
                            'old': old_value, 'new': new_value})

    consider('user', 'first_name', 'First name', candidate['first_name'], user.first_name)
    consider('user', 'last_name', 'Last name', candidate['last_name'], user.last_name)
    consider('user', 'email', 'Email', candidate['email'], (user.email or '').lower())

    # Only *fill in* a missing Person Id (never clobber a different one).
    if candidate['person_id'] and not (profile.person_id or ''):
        changes.append({'target': 'profile', 'field': 'person_id', 'label': 'Person Id',
                        'old': '', 'new': candidate['person_id']})

    pdata = candidate['profile']
    for field in PROFILE_TEXT.values():
        consider('profile', field, _label(field), pdata.get(field, ''),
                 getattr(profile, field, '') or '')
    for field in PROFILE_DATES.values():
        old = getattr(profile, field, None)
        consider('profile', field, _label(field), pdata.get(field, ''),
                 old.isoformat() if old else '')

    new_age = pdata.get('age')
    if new_age is not None and new_age != getattr(profile, 'age', None):
        changes.append({'target': 'profile', 'field': 'age', 'label': 'Age',
                        'old': getattr(profile, 'age', None), 'new': new_age})

    new_ud = pdata.get('update_date')
    old_ud = getattr(profile, 'update_date', None)
    if new_ud and new_ud != (old_ud.isoformat() if old_ud else ''):
        changes.append({'target': 'profile', 'field': 'update_date', 'label': 'Update date',
                        'old': old_ud.isoformat() if old_ud else '', 'new': new_ud})

    return changes


def preview_people_sync(candidates):
    """Classify canonical candidate dicts against existing accounts.

    Returns ``{'new_people', 'changed', 'unchanged', 'blank', 'total'}``.
    ``changed`` items are ``{'candidate', 'user_id', 'changes'}``.
    """
    profiles_by_pid = {
        p.person_id: p
        for p in ParishProfile.objects.select_related('user').exclude(person_id='')
    }
    users_by_email = {}
    for user in User.objects.exclude(email=''):
        users_by_email.setdefault(user.email.lower(), user)

    new_people, changed = [], []
    unchanged = blank = 0
    seen_pids, seen_emails = set(), set()

    for candidate in candidates:
        pid = candidate['person_id']
        email = candidate['email']
        if not (candidate['first_name'] or candidate['last_name'] or email):
            blank += 1
            continue
        if (pid and pid in seen_pids) or (email and email in seen_emails):
            continue
        if pid:
            seen_pids.add(pid)
        if email:
            seen_emails.add(email)

        profile = profiles_by_pid.get(pid) if pid else None
        user = profile.user if profile else (users_by_email.get(email) if email else None)
        if user is None:
            new_people.append(candidate)
            continue

        if profile is None:
            profile = _profile_for(user)
        target_profile = profile if profile is not None else ParishProfile(user=user)
        item_changes = diff_candidate(candidate, user, target_profile)
        if item_changes:
            changed.append({'candidate': candidate, 'user_id': user.id, 'changes': item_changes})
        else:
            unchanged += 1

    return {
        'new_people': new_people,
        'changed': changed,
        'unchanged': unchanged,
        'blank': blank,
        'total': len(new_people) + len(changed) + unchanged + blank,
    }


def apply_people_updates(changed):
    """Apply the pre-computed ``changed`` items to existing accounts."""
    updated = fields_changed = 0
    for item in changed:
        changes = item.get('changes') or []
        if not changes:
            continue
        try:
            user = User.objects.get(pk=item['user_id'])
        except User.DoesNotExist:
            continue

        with transaction.atomic():
            profile = _profile_for(user)
            if profile is None:
                profile = ParishProfile(user=user, person_id=item['candidate'].get('person_id', ''))
            user_fields = []
            profile_dirty = profile.pk is None
            for change in changes:
                field, new = change['field'], change['new']
                if change['target'] == 'user':
                    setattr(user, field, new)
                    user_fields.append(field)
                elif field in PROFILE_DATES.values():
                    setattr(profile, field, _parse_iso_date(new))
                    profile_dirty = True
                elif field == 'update_date':
                    setattr(profile, field, _parse_iso_datetime(new))
                    profile_dirty = True
                elif field == 'age':
                    setattr(profile, field, new)
                    profile_dirty = True
                else:
                    setattr(profile, field, (new or '')[:1000])
                    profile_dirty = True
            if user_fields:
                user.save(update_fields=user_fields)
            if profile_dirty:
                profile.save()
        updated += 1
        fields_changed += len(changes)

    return {'updated': updated, 'fields_changed': fields_changed}


def apply_people_sync(new_people, changed, password=DEFAULT_PASSWORD,
                      add_group=GROUP_PARISHIONER):
    """Create new people (added to ``add_group``) and update changed ones."""
    create_result = create_people_from_candidates(
        new_people, password=password, add_group=add_group
    )
    update_result = apply_people_updates(changed) if changed else {'updated': 0, 'fields_changed': 0}
    return {
        'created': create_result['created'],
        'already_imported': create_result['already_imported'],
        'email_exists': create_result['email_exists'],
        'blank': create_result['blank'],
        'updated': update_result['updated'],
        'fields_changed': update_result['fields_changed'],
    }
