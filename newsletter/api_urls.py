"""The newsletter API (``newsletter/api.py``), mounted at ``/newsletter/api/``
outside ``i18n_patterns`` — a script has no use for an ``/en/`` twin."""
from django.urls import path

from . import api

app_name = "newsletter_api"

urlpatterns = [
    path("campaigns/", api.campaigns, name="campaigns"),
    path("campaigns/<int:pk>/", api.campaign_detail, name="campaign"),
    path("campaigns/<int:pk>/test/", api.campaign_test, name="campaign_test"),
    path("campaigns/<int:pk>/send/", api.campaign_send, name="campaign_send"),
]
