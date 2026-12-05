"""Documents for ministries and council meetings as a small JSON API.

A script on a council member's computer (the parish assistant) files monthly
reports and the like where they belong, with no login session:

* ``GET  /council/api/documents/``           — ministries and meetings to file into
* ``POST /council/api/documents/ministry/``  — add a file to a ministry's library
* ``POST /council/api/documents/meeting/``   — attach a file to a council meeting
* ``POST /council/api/documents/meetings/``  — create a planned council meeting
* ``POST /council/api/documents/meetings/<id>/`` — correct a meeting's status,
  date, time or location
* ``POST /council/api/documents/report/``    — add a council ``Report``
  (financial / activity / other)
* ``POST /council/api/documents/protocol/``  — add a ``Protocol`` (minutes),
  optionally linked to a meeting

The GET answer also lists the reports and protocols already on the site (id,
title, flags) so the same paper is not filed twice.

Auth: ``Authorization: Bearer <token>``, checked against
``settings.DOCUMENTS_API_TOKEN_SHA256`` (only the hash lives in settings).
Blank switches the API off: every call is a 401.

Uploads are ``multipart/form-data``; the meeting endpoints also take JSON.
Every write takes ``dry_run``: everything is checked — the token, the target,
the category, the file's size, extension and first bytes — and the answer says
what would be created, but nothing is written.

The records are the ones the portal's own forms make (``ministries.
MinistryDocument`` / ``MeetingDocument`` in private storage, the models' own
``upload_to``), with ``uploaded_by`` left empty because no person is signed
in. A ministry upload calls the ministries app's "new document" notifier when
it has one (``ministries.notifications.notify_new_document(document)``;
``notify=false`` skips it, and ``notified`` in the answer says whether a
notifier ran). Attaching to a meeting sends nothing, as on the page. A new
planned meeting sends nothing either: the daily ``send_council_reminders``
picks it up 7 and 1 days before, as it does for any planned meeting.

A new report or protocol sends nothing. Both default to ``council_only=true``
and ``is_published=true``; ``council_only=false`` shares a published one with
approved parishioners on the council's Documents page (``/council/documents/``).
``body`` (and a protocol's ``decisions``) is plain text and kept as typed. A
report needs a file or a body; a protocol may be text only. The same title as
an existing report (or protocol) is a 409, as for the uploads.
"""
import json
import logging
from datetime import date, time

from django.conf import settings
from django.http import JsonResponse
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from ministries.models import VISIBILITY_CHOICES as MINISTRY_VISIBILITY_CHOICES
from ministries.models import Ministry, MinistryDocument

from .bearer import bearer_matches
from .models import Meeting, MeetingDocument, Protocol, Report

logger = logging.getLogger(__name__)

# What a report, a scan or a spreadsheet arrives as — and the first bytes each
# kind starts with, so a renamed file is not taken for what it is not.
# .docx and .xlsx are zip archives.
ZIP_MAGIC = (b'PK\x03\x04',)
ALLOWED_TYPES = {
    'pdf': (b'%PDF-',),
    'docx': ZIP_MAGIC,
    'xlsx': ZIP_MAGIC,
    'png': (b'\x89PNG\r\n\x1a\n',),
    'jpg': (b'\xff\xd8\xff',),
    'jpeg': (b'\xff\xd8\xff',),
}
MAX_MEETINGS = 200
# How many reports / protocols the GET answer lists, newest first.
MAX_LISTED = 500
# How far ahead a planned meeting may be put — a mistyped year stays out.
MAX_DAYS_AHEAD = 2 * 366
# How far back an existing meeting's date may be corrected.
MAX_DAYS_BACK = 3 * 366
MAX_ID = 2 ** 63 - 1


def max_upload_bytes():
    return getattr(settings, 'DOCUMENTS_API_MAX_UPLOAD_BYTES', 20 * 1024 * 1024)


class ApiError(Exception):
    """A request problem the caller can fix — answered with ``status``."""

    def __init__(self, message, status=400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def token_is_valid(auth_header):
    return bearer_matches(auth_header, getattr(settings, 'DOCUMENTS_API_TOKEN_SHA256', ''))


def _error(message, status, **extra):
    return JsonResponse({'ok': False, 'error': message, **extra}, status=status)


def _api_view(method):
    """CSRF-exempt, one HTTP method, bearer token, and JSON for every failure.

    The method is checked before the token, as the other APIs do.
    """
    def decorator(view):
        @csrf_exempt
        def wrapped(request, *args, **kwargs):
            if request.method != method:
                response = _error('method not allowed', 405)
                response['Allow'] = method
                return response
            if not token_is_valid(request.headers.get('Authorization', '')):
                return _error('unauthorized', 401)
            try:
                return view(request, *args, **kwargs)
            except ApiError as exc:
                return _error(str(exc), exc.status, **exc.extra)
        wrapped.__name__ = view.__name__
        wrapped.__doc__ = view.__doc__
        return wrapped
    return decorator


# ── Reading the request ───────────────────────────────────────────────────────

def _fields(request):
    """The request's fields — a JSON object, or the form/multipart fields."""
    if (request.content_type or '').startswith('application/json'):
        try:
            data = json.loads(request.body.decode('utf-8') or '{}')
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApiError('body must be JSON')
        if not isinstance(data, dict):
            raise ApiError('body must be a JSON object')
        return data
    return {key: request.POST.get(key) for key in request.POST}


def _flag(raw, field, default=False):
    """A yes/no field: a JSON bool, or a form's true/false/1/0/yes/no."""
    if raw is None or raw == '':
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in ('1', 'true', 'yes', 'on'):
            return True
        if text in ('0', 'false', 'no', 'off'):
            return False
    raise ApiError(f'{field} must be true or false')


def _text(data, field, model, required=False):
    """A text field, stripped, checked against the model column's length."""
    raw = data.get(field)
    if raw is None:
        raw = ''
    if not isinstance(raw, str):
        raise ApiError(f'{field} must be text')
    value = raw.strip()
    if required and not value:
        raise ApiError(f'{field} is required')
    limit = model._meta.get_field(field).max_length
    if limit and len(value) > limit:
        raise ApiError(f'{field} must be at most {limit} characters')
    return value


def _choice(data, field, choices, default):
    raw = data.get(field)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return default
    value = raw.strip().lower() if isinstance(raw, str) else raw
    allowed = [key for key, _ in choices]
    if value not in allowed:
        raise ApiError(f'{field} must be one of: {", ".join(allowed)}',
                       allowed=allowed)
    return value


def _id(raw, field):
    if isinstance(raw, str) and raw.strip().isascii() and raw.strip().isdigit():
        raw = int(raw.strip())
    if not isinstance(raw, int) or isinstance(raw, bool) or not 1 <= raw <= MAX_ID:
        raise ApiError(f'{field} must be an id')
    return raw


def _upload(request):
    """The one uploaded file — present, small enough, of an allowed type."""
    files = request.FILES.getlist('file')
    if not files:
        raise ApiError('file is required (multipart/form-data, field "file")')
    if len(files) > 1 or len(request.FILES) > 1:
        raise ApiError('send exactly one file, in the field "file"')
    upload = files[0]
    name = (upload.name or '').rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
    extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
    if extension not in ALLOWED_TYPES:
        raise ApiError(
            f'file type ".{extension}" is not accepted' if extension
            else 'the file name has no extension',
            allowed_extensions=sorted(ALLOWED_TYPES))
    if upload.size > max_upload_bytes():
        raise ApiError(
            f'file is too large ({upload.size} bytes; at most '
            f'{max_upload_bytes()})', status=413)
    if not upload.size:
        raise ApiError('file is empty')
    upload.seek(0)
    head = upload.read(16)
    upload.seek(0)
    if not any(head.startswith(magic) for magic in ALLOWED_TYPES[extension]):
        raise ApiError(f'file does not look like a .{extension} file')
    return upload, name


def _optional_upload(request):
    """The uploaded file if one was sent (checked as ``_upload`` checks it),
    else ``(None, '')``."""
    if not request.FILES:
        return None, ''
    return _upload(request)


def _paragraphs(data, field, model):
    """Plain text from the caller, kept as typed (the protocol and report
    pages show it with its line breaks). Blank stays blank."""
    return _text(data, field, model)


def _would_store_as(model, upload_name):
    """The storage name the file would get — what ``upload_to`` makes of it."""
    field = model._meta.get_field('file')
    return field.generate_filename(None, upload_name)


def _absolute(request, path):
    return request.build_absolute_uri(path)


def _url(request, name, *args):
    """Absolute URL of a named page, or None when that page is not there
    (the ministries app owns its own URLs)."""
    try:
        return _absolute(request, reverse(name, args=args))
    except NoReverseMatch:
        return None


def _notify_ministry(doc):
    """Call the ministries app's "new document" notifier, if it has one.
    Returns whether a notifier ran."""
    try:
        from ministries.notifications import notify_new_document
    except ImportError:
        return False
    try:
        notify_new_document(doc)
    except Exception:  # noqa: BLE001 — a failed e-mail must not lose the upload
        logger.exception('Ministry document notification failed for %s', doc.pk)
        return False
    return True


# ── Writing the answer ────────────────────────────────────────────────────────

def _ministry_json(ministry):
    return {'id': ministry.pk, 'slug': ministry.slug, 'name': ministry.name}


def _meeting_json(meeting):
    return {
        'id': meeting.pk,
        'title': meeting.title,
        'date': meeting.date.isoformat(),
        'time': meeting.time.strftime('%H:%M') if meeting.time else None,
        'location': meeting.location,
        'status': meeting.status,
        'is_upcoming': meeting.is_upcoming,
    }


def _ministry_doc_json(request, doc):
    return {
        'id': doc.pk,
        'title': doc.title,
        'description': doc.description,
        'category': doc.category,
        'visibility': doc.visibility,
        'file_name': doc.file.name,
        'url': _url(request, 'ministries:document_download', doc.pk),
        'ministry_url': _url(request, 'ministries:ministry_detail', doc.ministry.slug),
    }


def _meeting_doc_json(request, doc):
    return {
        'id': doc.pk,
        'title': doc.title,
        'description': doc.description,
        'category': doc.category,
        'council_only': doc.council_only,
        'file_name': doc.file.name,
        'url': _absolute(request, reverse('council:document_download', args=[doc.pk])),
        'meeting_url': _absolute(
            request, reverse('council:meeting_detail', args=[doc.meeting_id])),
    }


def _report_json(request, report, brief=False):
    data = {
        'id': report.pk,
        'title': report.title,
        'category': report.category,
        'period': report.period,
        'council_only': report.council_only,
        'is_published': report.is_published,
    }
    if brief:
        return data
    data.update({
        'file_name': report.file.name if report.file else None,
        'url': _absolute(request, reverse('council:report_download', args=[report.pk]))
        if report.file else None,
        'documents_url': _absolute(request, reverse('council:council_documents')),
    })
    return data


def _protocol_json(request, protocol, brief=False):
    data = {
        'id': protocol.pk,
        'title': protocol.title,
        'meeting': protocol.meeting_id,
        'meeting_date': protocol.meeting.date.isoformat() if protocol.meeting else None,
        'council_only': protocol.council_only,
        'is_published': protocol.is_published,
    }
    if brief:
        return data
    data.update({
        'file_name': protocol.file.name if protocol.file else None,
        'url': _absolute(request, reverse('council:protocol_detail', args=[protocol.pk])),
        'download_url': _absolute(
            request, reverse('council:protocol_download', args=[protocol.pk]))
        if protocol.file else None,
        'documents_url': _absolute(request, reverse('council:council_documents')),
    })
    return data


def _same_title(queryset, title):
    """The record in ``queryset`` with this title, ignoring case — compared in
    Python, because SQLite folds only ASCII letters and titles are Russian."""
    wanted = title.casefold()
    for obj in queryset.order_by('pk'):
        if obj.title.casefold() == wanted:
            return obj
    return None


def _meeting_date(raw):
    """A meeting's date: YYYY-MM-DD, at most MAX_DAYS_BACK back and
    MAX_DAYS_AHEAD ahead of today (a mistyped year stays out)."""
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError('date is required, as YYYY-MM-DD')
    try:
        day = date.fromisoformat(raw.strip())
    except ValueError:
        raise ApiError('date must be YYYY-MM-DD')
    offset = (day - timezone.localdate()).days
    if offset > MAX_DAYS_AHEAD:
        raise ApiError(f'date must be within {MAX_DAYS_AHEAD} days of today')
    if offset < -MAX_DAYS_BACK:
        raise ApiError(f'date must be within {MAX_DAYS_BACK} days before today')
    return day


def _meeting_time(raw):
    """HH:MM, or None for blank / null (no time)."""
    if raw in (None, ''):
        return None
    if not isinstance(raw, str):
        raise ApiError('time must be HH:MM')
    try:
        return time.fromisoformat(raw.strip())
    except ValueError:
        raise ApiError('time must be HH:MM')


def _no_meeting_on(day, exclude=None):
    """409 when another meeting already sits on ``day`` — the parish holds
    one a day, and the recording hook finds a meeting by its date."""
    others = Meeting.objects.filter(date=day)
    if exclude is not None:
        others = others.exclude(pk=exclude.pk)
    existing = others.order_by('-time', '-pk').first()
    if existing:
        raise ApiError('there is already a meeting on that date', 409,
                       existing=_meeting_json(existing))


# ── Endpoints ─────────────────────────────────────────────────────────────────

@_api_view('GET')
def documents_targets(request):
    """Where a document can go, and the reports and protocols already filed.
    ``?upcoming=1`` keeps only planned meetings from today on; meetings,
    reports and protocols are newest first either way."""
    upcoming = _flag(request.GET.get('upcoming'), 'upcoming')
    meetings = Meeting.objects.order_by('-date', '-time', '-pk')
    if upcoming:
        meetings = meetings.filter(
            status=Meeting.Status.PLANNED, date__gte=timezone.localdate())
    return JsonResponse({
        'ok': True,
        'today': timezone.localdate().isoformat(),
        'ministries': [
            _ministry_json(m)
            for m in Ministry.objects.filter(is_active=True).order_by('name')
        ],
        'meetings': [_meeting_json(m) for m in meetings[:MAX_MEETINGS]],
        'ministry_document_categories': [k for k, _ in MinistryDocument.Category.choices],
        'ministry_document_visibilities': [k for k, _ in MINISTRY_VISIBILITY_CHOICES],
        'meeting_document_categories': [k for k, _ in MeetingDocument.Category.choices],
        'reports': [
            _report_json(request, r, brief=True)
            for r in Report.objects.order_by('-created_at', '-pk')[:MAX_LISTED]
        ],
        'protocols': [
            _protocol_json(request, p, brief=True)
            for p in Protocol.objects.select_related('meeting')
            .order_by('-created_at', '-pk')[:MAX_LISTED]
        ],
        'report_categories': [k for k, _ in Report.Category.choices],
        'allowed_extensions': sorted(ALLOWED_TYPES),
        'max_upload_bytes': max_upload_bytes(),
    })


@_api_view('POST')
def ministry_document_upload(request):
    """Add a file to a ministry's document library.

    Fields: ``ministry`` (slug), ``title``, ``file``; optional ``description``,
    ``category`` (default general), ``visibility`` (default the model's:
    members of the ministry), ``notify`` (default true), ``dry_run``.
    A document of the same title already in that ministry is a 409.
    """
    data = _fields(request)
    slug = data.get('ministry')
    if not isinstance(slug, str) or not slug.strip():
        raise ApiError('ministry (a slug) is required')
    ministry = Ministry.objects.filter(slug=slug.strip(), is_active=True).first()
    if ministry is None:
        raise ApiError('no such ministry', 404)

    title = _text(data, 'title', MinistryDocument, required=True)
    description = _text(data, 'description', MinistryDocument)
    category = _choice(data, 'category', MinistryDocument.Category.choices,
                       MinistryDocument.Category.GENERAL)
    visibility = _choice(data, 'visibility', MINISTRY_VISIBILITY_CHOICES,
                         MinistryDocument._meta.get_field('visibility').default)
    notify = _flag(data.get('notify'), 'notify', default=True)
    dry_run = _flag(data.get('dry_run'), 'dry_run')
    upload, name = _upload(request)

    existing = _same_title(ministry.documents.all(), title)
    if existing:
        raise ApiError(
            'this ministry already has a document with that title',
            409, existing=_ministry_doc_json(request, existing))

    answer = {'ok': True, 'dry_run': dry_run, 'ministry': _ministry_json(ministry)}
    if dry_run:
        answer['would_create'] = {
            'title': title, 'description': description, 'category': category,
            'visibility': visibility, 'file_name': _would_store_as(MinistryDocument, name),
            'size': upload.size, 'notify': notify,
        }
    else:
        doc = MinistryDocument(
            ministry=ministry, title=title, description=description,
            category=category, visibility=visibility,
        )
        doc.file.save(name, upload, save=False)
        doc.save()
        answer['document'] = _ministry_doc_json(request, doc)
        answer['notified'] = _notify_ministry(doc) if notify else False
    logger.info('Documents API: ministry upload "%s" to %s (dry_run=%s)',
                title, ministry.slug, dry_run)
    return JsonResponse(answer, status=200 if dry_run else 201)


@_api_view('POST')
def meeting_document_upload(request):
    """Attach a file to a council meeting.

    Fields: ``meeting`` (id), ``title``, ``file``; optional ``description``,
    ``category`` (default other), ``council_only`` (default true, as the
    form), ``dry_run``. A file of the same title already on that meeting is
    a 409.
    """
    data = _fields(request)
    meeting = Meeting.objects.filter(pk=_id(data.get('meeting'), 'meeting')).first()
    if meeting is None:
        raise ApiError('no such meeting', 404)

    title = _text(data, 'title', MeetingDocument, required=True)
    description = _text(data, 'description', MeetingDocument)
    category = _choice(data, 'category', MeetingDocument.Category.choices,
                       MeetingDocument.Category.OTHER)
    council_only = _flag(data.get('council_only'), 'council_only', default=True)
    dry_run = _flag(data.get('dry_run'), 'dry_run')
    upload, name = _upload(request)

    existing = _same_title(meeting.documents.all(), title)
    if existing:
        raise ApiError(
            'this meeting already has a file with that title',
            409, existing=_meeting_doc_json(request, existing))

    answer = {'ok': True, 'dry_run': dry_run, 'meeting': _meeting_json(meeting)}
    if dry_run:
        answer['would_create'] = {
            'title': title, 'description': description, 'category': category,
            'council_only': council_only,
            'file_name': _would_store_as(MeetingDocument, name), 'size': upload.size,
        }
    else:
        doc = MeetingDocument(
            meeting=meeting, title=title, description=description,
            category=category, council_only=council_only,
        )
        doc.file.save(name, upload, save=False)
        doc.save()
        answer['document'] = _meeting_doc_json(request, doc)
    logger.info('Documents API: meeting upload "%s" to meeting %s (dry_run=%s)',
                title, meeting.pk, dry_run)
    return JsonResponse(answer, status=200 if dry_run else 201)


@_api_view('POST')
def meeting_create(request):
    """Create a planned council meeting.

    Fields (JSON or form): ``title``, ``date`` (YYYY-MM-DD, today or later);
    optional ``time`` (HH:MM), ``location``, ``dry_run``. A meeting already on
    that date is a 409 — the parish holds one a day, and the recording hook
    finds a meeting by its date.
    """
    data = _fields(request)
    title = _text(data, 'title', Meeting, required=True)
    location = _text(data, 'location', Meeting)

    day = _meeting_date(data.get('date'))
    if day < timezone.localdate():
        raise ApiError('date is in the past; a planned meeting is today or later')
    at = _meeting_time(data.get('time'))
    dry_run = _flag(data.get('dry_run'), 'dry_run')

    _no_meeting_on(day)

    meeting = Meeting(title=title, date=day, time=at, location=location,
                      status=Meeting.Status.PLANNED)
    if not dry_run:
        meeting.save()
    logger.info('Documents API: meeting "%s" on %s (dry_run=%s)',
                title, day.isoformat(), dry_run)
    answer = {'ok': True, 'dry_run': dry_run}
    if dry_run:
        answer['would_create'] = {k: v for k, v in _meeting_json(meeting).items()
                                  if k != 'id'}
    else:
        answer['meeting'] = _meeting_json(meeting)
        answer['meeting_url'] = _absolute(
            request, reverse('council:meeting_detail', args=[meeting.pk]))
    return JsonResponse(answer, status=200 if dry_run else 201)


UPDATABLE_MEETING_FIELDS = ('status', 'date', 'time', 'location')


@_api_view('POST')
def meeting_update(request, pk):
    """Correct a meeting: any of ``status`` (planned/held/cancelled), ``date``
    (YYYY-MM-DD), ``time`` (HH:MM; blank or null clears it), ``location``,
    plus ``dry_run``. Fields left out are left alone.

    A date another meeting already has is a 409, as when creating one. The
    answer carries the meeting ``before`` and ``after`` and which fields
    ``changed``. Nothing is emailed: ``Meeting`` has no signals, and
    ``reminders_sent`` is left as it is, so moving a planned meeting does not
    make the daily reminder resend a reminder it already sent.
    """
    data = _fields(request)
    meeting = Meeting.objects.filter(pk=_id(pk, 'meeting')).first()
    if meeting is None:
        raise ApiError('no such meeting', 404)
    unknown = sorted(
        key for key in data
        if key not in UPDATABLE_MEETING_FIELDS and key != 'dry_run')
    if unknown:
        raise ApiError('these fields cannot be changed here', unknown_fields=unknown,
                       allowed=list(UPDATABLE_MEETING_FIELDS))
    if not any(key in data for key in UPDATABLE_MEETING_FIELDS):
        raise ApiError('nothing to change; send any of: '
                       + ', '.join(UPDATABLE_MEETING_FIELDS))

    changes = {}
    if 'status' in data:
        if not isinstance(data['status'], str) or not data['status'].strip():
            raise ApiError('status must be one of: '
                           + ', '.join(k for k, _ in Meeting.Status.choices))
        changes['status'] = _choice(data, 'status', Meeting.Status.choices, None)
    if 'date' in data:
        changes['date'] = _meeting_date(data['date'])
    if 'time' in data:
        changes['time'] = _meeting_time(data['time'])
    if 'location' in data:
        changes['location'] = _text(data, 'location', Meeting)
    dry_run = _flag(data.get('dry_run'), 'dry_run')

    if 'date' in changes:
        _no_meeting_on(changes['date'], exclude=meeting)

    before = _meeting_json(meeting)
    changed = [field for field, value in changes.items()
               if getattr(meeting, field) != value]
    for field in changed:
        setattr(meeting, field, changes[field])
    after = _meeting_json(meeting)

    warnings = []
    if meeting.status == Meeting.Status.PLANNED and meeting.date < timezone.localdate():
        warnings.append('the meeting is planned but its date has passed')
    if meeting.status == Meeting.Status.HELD and meeting.date > timezone.localdate():
        warnings.append('the meeting is marked held but its date is still ahead')

    if changed and not dry_run:
        meeting.save(update_fields=changed)
    logger.info('Documents API: meeting %s update %s (dry_run=%s)',
                meeting.pk, changed, dry_run)
    return JsonResponse({
        'ok': True,
        'dry_run': dry_run,
        'changed': changed,
        'before': before,
        'after': after,
        'warnings': warnings,
        'meeting_url': _absolute(
            request, reverse('council:meeting_detail', args=[meeting.pk])),
    })


@_api_view('POST')
def report_create(request):
    """Add a council report.

    Fields: ``title``; a ``file`` or a ``body`` (or both); optional
    ``category`` (financial / activity / other, default financial as the
    form), ``period`` (e.g. "2027", "Q1 2026"), ``body`` (plain text),
    ``council_only`` (default true), ``is_published`` (default true),
    ``dry_run``. A report of the same title is a 409.
    """
    data = _fields(request)
    title = _text(data, 'title', Report, required=True)
    category = _choice(data, 'category', Report.Category.choices,
                       Report._meta.get_field('category').default)
    period = _text(data, 'period', Report)
    body = _paragraphs(data, 'body', Report)
    council_only = _flag(data.get('council_only'), 'council_only', default=True)
    is_published = _flag(data.get('is_published'), 'is_published', default=True)
    dry_run = _flag(data.get('dry_run'), 'dry_run')
    upload, name = _optional_upload(request)
    if upload is None and not body:
        raise ApiError('a report needs a file (multipart field "file") or a body')

    existing = _same_title(Report.objects.all(), title)
    if existing:
        raise ApiError('there is already a report with that title', 409,
                       existing=_report_json(request, existing))

    answer = {'ok': True, 'dry_run': dry_run}
    if dry_run:
        answer['would_create'] = {
            'title': title, 'category': category, 'period': period,
            'has_body': bool(body), 'council_only': council_only,
            'is_published': is_published,
            'file_name': _would_store_as(Report, name) if upload else None,
            'size': upload.size if upload else None,
        }
    else:
        report = Report(
            title=title, category=category, period=period, body=body,
            council_only=council_only, is_published=is_published,
        )
        if upload is not None:
            report.file.save(name, upload, save=False)
        report.save()
        answer['report'] = _report_json(request, report)
    logger.info('Documents API: report "%s" (dry_run=%s)', title, dry_run)
    return JsonResponse(answer, status=200 if dry_run else 201)


@_api_view('POST')
def protocol_create(request):
    """Add a protocol (the minutes of a meeting).

    Fields: ``title``; optional ``meeting`` (id), ``body`` and ``decisions``
    (plain text), ``file``, ``council_only`` (default true), ``is_published``
    (default true), ``dry_run``. A protocol needs a file, a body or decisions.
    A protocol of the same title is a 409.
    """
    data = _fields(request)
    meeting = None
    if data.get('meeting') not in (None, ''):
        meeting = Meeting.objects.filter(pk=_id(data.get('meeting'), 'meeting')).first()
        if meeting is None:
            raise ApiError('no such meeting', 404)
    title = _text(data, 'title', Protocol, required=True)
    body = _paragraphs(data, 'body', Protocol)
    decisions = _paragraphs(data, 'decisions', Protocol)
    council_only = _flag(data.get('council_only'), 'council_only', default=True)
    is_published = _flag(data.get('is_published'), 'is_published', default=True)
    dry_run = _flag(data.get('dry_run'), 'dry_run')
    upload, name = _optional_upload(request)
    if upload is None and not body and not decisions:
        raise ApiError('a protocol needs a file (multipart field "file"), '
                       'a body or decisions')

    existing = _same_title(Protocol.objects.all(), title)
    if existing:
        raise ApiError('there is already a protocol with that title', 409,
                       existing=_protocol_json(request, existing))

    answer = {'ok': True, 'dry_run': dry_run,
              'meeting': _meeting_json(meeting) if meeting else None}
    if dry_run:
        answer['would_create'] = {
            'title': title, 'meeting': meeting.pk if meeting else None,
            'has_body': bool(body), 'has_decisions': bool(decisions),
            'council_only': council_only, 'is_published': is_published,
            'file_name': _would_store_as(Protocol, name) if upload else None,
            'size': upload.size if upload else None,
        }
    else:
        protocol = Protocol(
            meeting=meeting, title=title, body=body, decisions=decisions,
            council_only=council_only, is_published=is_published,
        )
        if upload is not None:
            protocol.file.save(name, upload, save=False)
        protocol.save()
        answer['protocol'] = _protocol_json(request, protocol)
    logger.info('Documents API: protocol "%s" for meeting %s (dry_run=%s)',
                title, meeting.pk if meeting else None, dry_run)
    return JsonResponse(answer, status=200 if dry_run else 201)
