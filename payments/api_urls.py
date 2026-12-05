"""Machine endpoints of online giving, outside i18n_patterns (mounted at
/payments/api/ in annunciation/urls.py)."""
from django.urls import path

from . import pledges_api

app_name = "payments_api"

urlpatterns = [
    path("pledges/", pledges_api.pledges, name="pledges"),
]
