"""The token-protected Coffee Hour API (see ``ministries.coffee_api``).

Mounted outside ``i18n_patterns`` at ``/api/ministries/coffee-hour/`` so its
address never changes with the language.
"""

from django.urls import path

from . import coffee_api

app_name = "ministries_api"

urlpatterns = [
    path("", coffee_api.coffee_hour_state, name="coffee_hour_state"),
    path("assign/", coffee_api.coffee_hour_assign, name="coffee_hour_assign"),
    path("unassign/", coffee_api.coffee_hour_unassign, name="coffee_hour_unassign"),
    path("cycle/", coffee_api.coffee_hour_cycle, name="coffee_hour_cycle"),
]
