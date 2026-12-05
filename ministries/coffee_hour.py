"""Coffee Hour rota — duties, weeks and the volunteer rotation.

Everything the Coffee Hour ministry needs that is not a model or a view lives
here, so the portal page, the public page, the printed handout, the one-page
sheet, the PDF, the reminder and the API all say the same thing.

Two things worth knowing before changing this file:

* **The duties are data.** ``CoffeeHourDuty`` rows, translated with
  modeltranslation; ``duties()`` reads them in the active language and
  ``duty_pairs()`` in both, for the bilingual handout.
* **Assignments are the truth; the text fields are a mirror.** A week's people
  live in ``CoffeeHourAssignment`` rows, and ``sync_entry_names`` mirrors them
  into ``MinistryScheduleEntry.person_name``/``second_person_name`` so the PDF,
  the reminder and the plain schedule list read one place.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

SUNDAY_WEEKDAY = 6
# Three months ahead: far enough that a volunteer sees their turn coming.
DEFAULT_WEEKS_AHEAD = 13
PEOPLE_PER_SUNDAY = 4
PEOPLE_PER_COLUMN = 2

RU_MONTHS = [
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
]


# ── Duties ──────────────────────────────────────────────────────────────────

def _duty_rows(kind):
    from .models import CoffeeHourDuty

    return list(CoffeeHourDuty.objects.filter(kind=kind, is_active=True))


def duties():
    """The duties in the active language."""
    from .models import CoffeeHourDuty

    return [d.text for d in _duty_rows(CoffeeHourDuty.KIND_DUTY)]


def todo_items():
    from .models import CoffeeHourDuty

    return [d.text for d in _duty_rows(CoffeeHourDuty.KIND_CHECKLIST)]


def _pairs(rows):
    pairs = []
    for row in rows:
        ru = (getattr(row, "text_ru", "") or row.text or "").strip()
        en = (getattr(row, "text_en", "") or "").strip()
        pairs.append({"ru": ru, "en": en if en and en != ru else ""})
    return pairs


def duty_pairs():
    """The duties as ``{'ru', 'en'}`` dicts, for the bilingual handout."""
    from .models import CoffeeHourDuty

    return _pairs(_duty_rows(CoffeeHourDuty.KIND_DUTY))


def todo_pairs():
    from .models import CoffeeHourDuty

    return _pairs(_duty_rows(CoffeeHourDuty.KIND_CHECKLIST))


# ── Dates ───────────────────────────────────────────────────────────────────

def ru_date(day):
    """``date(2026, 8, 23)`` → ``'23 августа 2026'``."""
    if not day:
        return ""
    return f"{day.day} {RU_MONTHS[day.month - 1]} {day.year}"


def ru_short_date(day):
    return f"{day.day} {RU_MONTHS[day.month - 1]}"


def en_short_date(day):
    return f"{day:%b} {day.day}"


def next_sunday(today=None):
    today = today or timezone.localdate()
    return today + timedelta(days=(SUNDAY_WEEKDAY - today.weekday()) % 7)


def last_sunday(today=None):
    """The most recent Sunday, today included."""
    today = today or timezone.localdate()
    return today - timedelta(days=(today.weekday() + 1) % 7)


def week_start(day):
    """The Sunday that opens the week containing ``day`` (weeks run Sun–Sat)."""
    return day - timedelta(days=(day.weekday() + 1) % 7)


def range_label_ru(first, last):
    head = ru_short_date(first)
    if first.year != last.year:
        head += f" {first.year}"
    return f"{head} – {ru_short_date(last)} {last.year}"


def range_label_en(first, last):
    head = f"{first:%B} {first.day}"
    if first.year != last.year:
        head += f", {first.year}"
    return f"{head} – {last:%B} {last.day}, {last.year}"


# ── The people on the rota ──────────────────────────────────────────────────

def _user_relations(prefix):
    """``select_related`` paths for the phone-holding relations that exist.

    ``parish_profile`` belongs to the council area and may not exist yet;
    asking ``select_related`` for a missing relation is an error.
    """
    names = {f.name for f in get_user_model()._meta.get_fields()}
    return [f"{prefix}{rel}" for rel in ("portal_profile", "parish_profile", "membership_request")
            if rel in names]


def volunteers(ministry, active_only=False):
    from .models import CoffeeHourParticipant

    qs = CoffeeHourParticipant.objects.filter(ministry=ministry).select_related(
        "user", *_user_relations("user__"))
    if active_only:
        qs = qs.filter(is_active=True)
    return qs


def _duplicate_keys(person):
    """Shared name, e-mail or phone: the same human entered twice.

    The case that bit St Nina's parish was the same woman entered once by her
    full name and once by the short form she signs with — the contact details
    gave her away, so they count as identity too.
    """
    keys = set()
    name = " ".join(person.display_name.lower().split())
    if name:
        keys.add(("name", name))
    email = person.contact_email.lower().strip()
    if email:
        keys.add(("email", email))
    phone = "".join(ch for ch in person.contact_phone if ch.isdigit())
    if len(phone) >= 7:  # shorter is a fragment, not a number
        keys.add(("phone", phone[-10:]))
    return keys


def flag_duplicates(people):
    """Set ``possible_duplicate`` on everyone who shares a key with another.

    The list shows them rather than deciding which row to drop — only the
    leader knows which one carries the right details.
    """
    people = list(people)
    seen = {}
    for person in people:
        for key in _duplicate_keys(person):
            seen.setdefault(key, []).append(person)
    duplicated = {p.pk for sharers in seen.values() if len(sharers) > 1 for p in sharers}
    for person in people:
        person.possible_duplicate = person.pk in duplicated
    return people


def sync_entry_names(entry):
    """Mirror a week's assignments into the free-text name fields."""
    names = [a.participant.display_name for a in entry.coffee_assignments.select_related(
        "participant__user")]
    entry.person_name = ", ".join(names[:PEOPLE_PER_COLUMN])
    entry.second_person_name = ", ".join(names[PEOPLE_PER_COLUMN:])
    entry.save(update_fields=["person_name", "second_person_name"])
    return names


def entry_for_date(ministry, day, create=False):
    from .models import MinistryScheduleEntry

    entry = ministry.schedule_entries.filter(date=day).order_by("pk").first()
    if entry is None and create:
        entry = MinistryScheduleEntry.objects.create(ministry=ministry, date=day)
    return entry


def assign(ministry, day, participant):
    """Put a volunteer on a Sunday. Returns the (possibly new) entry."""
    from .models import CoffeeHourAssignment

    entry = entry_for_date(ministry, day, create=True)
    last = entry.coffee_assignments.order_by("-order").first()
    CoffeeHourAssignment.objects.get_or_create(
        entry=entry, participant=participant,
        defaults={"order": (last.order + 1) if last else 0},
    )
    sync_entry_names(entry)
    return entry


def unassign(entry, participant):
    """Take a volunteer off a Sunday.

    A week filled by assignment and now empty is removed, so a cleared Sunday
    doesn't linger as a blank row; weeks typed by hand are never touched.
    """
    deleted, _ = entry.coffee_assignments.filter(participant=participant).delete()
    if not deleted:
        return False
    if entry.coffee_assignments.exists():
        sync_entry_names(entry)
    else:
        entry.delete()
    return True


def unassign_from_date(ministry, day, participant):
    """:func:`unassign` by date — shared by the page and the API."""
    entry = entry_for_date(ministry, day)
    return entry is not None and unassign(entry, participant)


# ── Cycles ──────────────────────────────────────────────────────────────────

def cycle_progress(ministry, people=None):
    """Where the rota stands in the current cycle.

    A cycle is one pass through the active volunteers in which each serves
    once. It opens when a leader presses "start a new cycle"
    (``Ministry.cycle_started_on``) and **never rolls over on its own** — a
    rota that quietly freed everybody the moment the last person served was
    offering names again while the leader still read the list as spent.

    A turn counts when it falls on or after the cycle's start: an assignment
    (including one still to come) or a hand-marked ``served_marked_on``.

    Returns ``{'served', 'remaining', 'size', 'complete'}``.
    """
    from .models import CoffeeHourAssignment

    people = list(people if people is not None else volunteers(ministry, active_only=True))
    size = len(people)
    start = ministry.cycle_started_on
    served = set()
    if size:
        turns = CoffeeHourAssignment.objects.filter(
            entry__ministry=ministry, participant_id__in=[p.pk for p in people])
        if start is not None:
            turns = turns.filter(entry__date__gte=start)
        served = set(turns.values_list("participant_id", flat=True))
        served.update(
            p.pk for p in people
            if p.served_marked_on is not None and (start is None or p.served_marked_on >= start)
        )
    return {
        "served": served,
        "remaining": [p for p in people if p.pk not in served],
        "size": size,
        "complete": bool(size) and len(served) >= size,
    }


def set_cycle_start(ministry, day):
    """Move the cycle boundary to an exact date.

    Hand-marked turns from before the new boundary are cleared: they belong
    to the cycle they fell in, and would come back to life if the boundary
    were ever moved earlier again.
    """
    from .models import CoffeeHourParticipant

    ministry.cycle_started_on = day
    ministry.save(update_fields=["cycle_started_on"])
    CoffeeHourParticipant.objects.filter(ministry=ministry, served_marked_on__lt=day).update(
        served_marked_on=None)
    return ministry


def start_new_cycle(ministry, day=None):
    """Open a fresh cycle, beginning after everything already planned.

    A leader who filled three Sundays ahead and then ends the cycle means
    those three Sundays belonged to the cycle that just closed; dating the
    boundary today would leave them inside the new one and the button would
    appear to free nobody.
    """
    day = day or timezone.localdate()
    last_planned = ministry.schedule_entries.order_by("-date").values_list("date", flat=True).first()
    if last_planned and last_planned >= day:
        day = last_planned + timedelta(days=1)
    return set_cycle_start(ministry, day)


def mark_served(participant, day=None):
    """Count a volunteer as having served without a Sunday on the rota."""
    participant.served_marked_on = day or last_sunday()
    participant.save(update_fields=["served_marked_on"])
    return participant


def clear_served_mark(participant):
    if participant.served_marked_on is not None:
        participant.served_marked_on = None
        participant.save(update_fields=["served_marked_on"])
    return participant


def _rotation_offset(ministry, volunteer_ids):
    """Start after whoever served most recently, so the circle continues."""
    from .models import CoffeeHourAssignment

    last = (
        CoffeeHourAssignment.objects.filter(entry__ministry=ministry)
        .order_by("-entry__date", "-order").values_list("participant_id", flat=True).first()
    )
    if last in volunteer_ids:
        return volunteer_ids.index(last) + 1
    return 0


def team_size(ministry):
    return getattr(ministry, "coffee_team_size", None) or PEOPLE_PER_SUNDAY


def generate_schedule(ministry, start_date=None, weeks=DEFAULT_WEEKS_AHEAD, per_sunday=None):
    """Fill the next ``weeks`` Sundays by rotating the active volunteers.

    Sundays that already have an entry are left exactly as they are, so a
    manual change is never overwritten — generating only fills gaps.

    With ``one_turn_per_cycle`` nobody serves twice while someone is still
    waiting; the last Sunday of a cycle takes whoever is left, and filling
    then **stops** rather than rolling into a cycle no leader opened.
    """
    from .models import CoffeeHourAssignment

    people = list(volunteers(ministry, active_only=True))
    if not people:
        return []
    per_sunday = per_sunday or team_size(ministry)
    one_turn = bool(ministry.one_turn_per_cycle)
    ids = [p.pk for p in people]
    cursor = _rotation_offset(ministry, ids)
    queue = cycle_progress(ministry, people)["remaining"] if one_turn else []
    start = start_date or next_sunday()
    taken = set(ministry.schedule_entries.filter(
        date__gte=start, date__lt=start + timedelta(weeks=weeks)).values_list("date", flat=True))

    created = []
    for index in range(weeks):
        day = start + timedelta(weeks=index)
        if day in taken:
            continue
        if one_turn:
            if not queue:
                break  # the cycle is spent; a leader opens the next one
            team, queue = queue[:per_sunday], queue[per_sunday:]
        else:
            team = [people[(cursor + slot) % len(people)]
                    for slot in range(min(per_sunday, len(people)))]
            cursor = (cursor + len(team)) % len(people)
        entry = entry_for_date(ministry, day, create=True)
        for slot, participant in enumerate(team):
            CoffeeHourAssignment.objects.create(entry=entry, participant=participant, order=slot)
        sync_entry_names(entry)
        created.append(entry)
    return created


# ── Weeks for the calendar ──────────────────────────────────────────────────

def build_weeks(ministry, start=None, weeks=DEFAULT_WEEKS_AHEAD, entries=None):
    """One block per Sunday from ``start``, plus any further-out planned week.

    Always ``weeks`` consecutive Sundays, so empty ones are visible and can be
    assigned into; a hand-added date months ahead still shows up.
    """
    from .fasting import guidance_map

    start = week_start(start or next_sunday())
    if entries is None:
        entries = (ministry.schedule_entries.filter(date__gte=start)
                   .prefetch_related("coffee_assignments__participant__user")
                   .select_related("person", "second_person").order_by("date"))
    by_week = {}
    for entry in entries:
        by_week.setdefault(week_start(entry.date), []).append(entry)
    sundays = [start + timedelta(weeks=i) for i in range(weeks)]
    sundays.extend(day for day in by_week if day not in sundays)
    sundays.sort()

    fasting = guidance_map(sundays)
    today = timezone.localdate()
    blocks = []
    for number, sunday in enumerate(sundays, start=1):
        week_entries = by_week.get(sunday, [])
        entry = week_entries[0] if week_entries else None
        people = list(entry.coffee_assignments.all()) if entry else []
        blocks.append({
            "number": number,
            "sunday": sunday,
            "end": sunday + timedelta(days=6),
            "ru_sunday": ru_date(sunday),
            "entry": entry,
            "extra_entries": week_entries[1:],
            "assignments": people,
            "assigned_ids": [a.participant_id for a in people],
            "names": [a.participant.display_name for a in people],
            "fasting": fasting[sunday],
            # "This Sunday" / "Next Sunday" — a relative "Week 1" changes
            # meaning every week.
            "weeks_away": max((sunday - today).days, 0) // 7,
            "is_today": sunday == today,
        })
    return blocks


# ── The one-page printed schedule ───────────────────────────────────────────
#
# The sheet for the hall's notice board: four to eight Sundays on one page, in
# Russian with the English underneath. Eight is the most that stays legible
# with the duties at the foot; four the least worth printing.

SHEET_MIN_WEEKS = 4
SHEET_MAX_WEEKS = 8
SHEET_DEFAULT_WEEKS = 8
SHEET_WEEK_CHOICES = (4, 6, 8)


def clamp_sheet_weeks(value):
    try:
        weeks = int(value)
    except (TypeError, ValueError):
        return SHEET_DEFAULT_WEEKS
    return max(SHEET_MIN_WEEKS, min(weeks, SHEET_MAX_WEEKS))


def leader_contacts(ministry):
    """The ministry's own leaders — whom a swap is reported to.

    Only those named on the ministry: council members lead every ministry for
    permission's sake, but nobody rings the treasurer about who brings the soup.
    """
    from .models import user_phone

    leaders = (ministry.leaders.filter(is_active=True)
               .select_related(*_user_relations(""))
               .order_by("first_name", "last_name", "username"))
    return [{"name": (u.get_full_name() or u.username).strip(), "phone": user_phone(u)}
            for u in leaders]


def print_sheet(ministry, start=None, weeks=SHEET_DEFAULT_WEEKS):
    """Everything the one-page schedule prints.

    Each row is a :func:`build_weeks` block plus ``people`` (``{'name',
    'phone'}``) and ``fast_span``: consecutive Sundays under the same guidance
    share one cell, printed on the first (``fast_span`` = rows it covers) and
    ``0`` on the rest — the Nativity Fast written out four times running is
    what pushed the old printout onto a second page.
    """
    weeks = clamp_sheet_weeks(weeks)
    start = week_start(start or next_sunday())
    entries = (ministry.schedule_entries
               .filter(date__gte=start, date__lt=start + timedelta(weeks=weeks))
               .prefetch_related("coffee_assignments__participant__user")
               .select_related("person", "second_person").order_by("date"))
    rows = build_weeks(ministry, start=start, weeks=weeks, entries=entries)[:weeks]

    group = None
    for index, row in enumerate(rows):
        row["line"] = index + 2  # the grid's first row is the column heads
        row["ru_day"] = ru_short_date(row["sunday"])
        row["en_day"] = en_short_date(row["sunday"])
        if row["assignments"]:
            row["people"] = [{"name": a.participant.display_name,
                              "phone": a.participant.contact_phone}
                             for a in row["assignments"]]
        elif row["entry"] and row["entry"].team_label:
            row["people"] = [{"name": n.strip(), "phone": ""}
                             for n in row["entry"].team_label.split(",") if n.strip()]
        else:
            row["people"] = []
        fasting = row["fasting"]
        key = (fasting["label_ru"], fasting["note_ru"])
        if group is not None and group["fasting_key"] == key:
            group["fast_span"] += 1
            row["fast_span"] = 0
        else:
            row["fast_span"] = 1
            group = row
        row["fasting_key"] = key

    first = rows[0]["sunday"] if rows else start
    last = rows[-1]["sunday"] if rows else start
    return {
        "rows": rows,
        "weeks": weeks,
        "start": start,
        "start_iso": start.isoformat(),
        "first": first,
        "last": last,
        "range_ru": range_label_ru(first, last),
        "range_en": range_label_en(first, last),
        "team_size": team_size(ministry),
        "duties": duty_pairs(),
        "leaders": leader_contacts(ministry),
    }


def coffee_ministry():
    """The parish's Coffee Hour ministry, for the public pages and the API."""
    from .models import Ministry

    flagged = Ministry.objects.filter(is_active=True, tracks_coffee_hour=True).first()
    if flagged is not None:
        return flagged
    for ministry in Ministry.objects.filter(is_active=True):
        if ministry.is_coffee_hour:
            return ministry
    return None
