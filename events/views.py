from django.shortcuts import render

from .models import Event

PAST_LIMIT = 10


def event_list(request):
    upcoming = Event.objects.upcoming().select_related("ministry")
    past = Event.objects.past().select_related("ministry")[:PAST_LIMIT]
    return render(request, "events/list.html", {"upcoming": upcoming, "past": past})
