"""Attendance statistics for the follow-up ministry.

The ministry records who came each weekend (Saturday evening + Sunday
morning). For everyone who has come at least once we count how many of the
most recent weekends they have missed *in a row*, and flag those past the
threshold so somebody can call.

Only people who have attended at least once are considered: someone who has
never come is not "missing", and counting their absences would drown the list.
"""

from collections import defaultdict

from django.contrib.auth import get_user_model
from django.db.models import Q

# Miss this many of the latest weekends in a row → somebody should call.
FOLLOWUP_MISS_THRESHOLD = 3


def attendance_stats(ministry):
    """Per-person stats, most at risk first.

    Each item: ``user``, ``present_count``, ``last_present``, ``miss_streak``,
    ``needs_followup``.
    """
    from .models import ServiceAttendance, ServiceWeekend

    weekends = list(ServiceWeekend.objects.filter(ministry=ministry)
                    .order_by("date").values_list("id", "date"))
    if not weekends:
        return []
    ids_newest_first = [wid for wid, _ in reversed(weekends)]
    weekend_date = dict(weekends)

    present = defaultdict(set)
    rows = (ServiceAttendance.objects.filter(weekend__ministry=ministry)
            .filter(Q(saturday=True) | Q(sunday=True)).values_list("user_id", "weekend_id"))
    for user_id, weekend_id in rows:
        present[user_id].add(weekend_id)
    if not present:
        return []

    users = {u.id: u for u in get_user_model().objects.filter(id__in=present.keys())}
    stats = []
    for user_id, attended in present.items():
        user = users.get(user_id)
        if user is None:
            continue
        streak = 0
        for weekend_id in ids_newest_first:
            if weekend_id in attended:
                break
            streak += 1
        stats.append({
            "user": user,
            "present_count": len(attended),
            "last_present": max(weekend_date[w] for w in attended),
            "miss_streak": streak,
            "needs_followup": streak >= FOLLOWUP_MISS_THRESHOLD,
        })
    stats.sort(key=lambda s: (not s["needs_followup"], -s["miss_streak"],
                              s["user"].last_name.lower(), s["user"].first_name.lower()))
    return stats


def followup_list(ministry):
    return [s for s in attendance_stats(ministry) if s["needs_followup"]]
