"""Machine endpoints of the council: no session, no CSRF, no language prefix.

Included at ``/council/`` *outside* ``i18n_patterns`` (see annunciation/urls.py)
so a script posts to one fixed address. Namespace ``council_api``.
"""
from django.urls import path

from . import documents_api, views

app_name = "council_api"

urlpatterns = [
    # Posted to by the amanu hook on the Mac that records the meeting (AMANU.md).
    path("amanu/ingest/", views.amanu_ingest, name="amanu_ingest"),
    # Ministry and meeting documents for the parish assistant (documents_api.py).
    path("api/documents/", documents_api.documents_targets, name="documents_api_targets"),
    path("api/documents/ministry/", documents_api.ministry_document_upload,
         name="documents_api_ministry"),
    path("api/documents/meeting/", documents_api.meeting_document_upload,
         name="documents_api_meeting"),
    path("api/documents/meetings/", documents_api.meeting_create,
         name="documents_api_meeting_create"),
    path("api/documents/meetings/<int:pk>/", documents_api.meeting_update,
         name="documents_api_meeting_update"),
    path("api/documents/report/", documents_api.report_create, name="documents_api_report"),
    path("api/documents/protocol/", documents_api.protocol_create,
         name="documents_api_protocol"),
]
