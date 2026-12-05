from django.urls import path

from . import views

app_name = "council"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("pending/", views.pending, name="pending"),
    path("request-access/", views.request_access, name="request_access"),
    path("approvals/", views.approvals, name="approvals"),
    path("approvals/<int:pk>/approve/", views.approval_approve, name="approval_approve"),
    path("approvals/<int:pk>/decline/", views.approval_decline, name="approval_decline"),
    path("parish-council/", views.council_home, name="council_home"),
    path("projects/add/", views.council_project_add, name="council_project_add"),
    path("council-project/<int:pk>/delete/", views.council_project_delete,
         name="council_project_delete"),
    path("sermon/ideas/", views.sermon_ideas, name="sermon_ideas"),
    path("meetings/<int:meeting_pk>/upload/", views.meeting_document_add,
         name="meeting_document_add"),
    path("meetings/<int:meeting_pk>/audio/", views.meeting_audio_add, name="meeting_audio_add"),
    path("meetings/<int:meeting_pk>/record/", views.meeting_record, name="meeting_record"),
    path("documents/", views.council_documents, name="council_documents"),
    path("documents/<int:pk>/delete/", views.meeting_document_delete,
         name="meeting_document_delete"),
    path("protocols/<int:pk>/protocol.txt", views.protocol_text_download, name="protocol_text"),
    path("recordings/<int:pk>/transcript.txt", views.recording_transcript_download,
         name="recording_transcript"),
    path("recordings/<int:pk>/summary.md", views.recording_summary_download,
         name="recording_summary"),
    path("mailing/count/", views.mailing_audience_count, name="mailing_audience_count"),
    path("mailing/ai/write/", views.mailing_ai_write, name="mailing_ai_write"),
    path("mailing/ai/improve/", views.mailing_ai_improve, name="mailing_ai_improve"),
    path("mailing/reminder/", views.mailing_reminder, name="mailing_reminder"),

    path("meetings/", views.meeting_list, name="meeting_list"),
    path("meetings/new/", views.meeting_form, name="meeting_new"),
    path("meetings/<int:pk>/", views.meeting_detail, name="meeting_detail"),
    path("meetings/<int:pk>/edit/", views.meeting_form, name="meeting_edit"),

    path("protocols/", views.protocol_list, name="protocol_list"),
    path("protocols/new/", views.protocol_form, name="protocol_new"),
    path("protocols/<int:pk>/", views.protocol_detail, name="protocol_detail"),
    path("protocols/<int:pk>/edit/", views.protocol_form, name="protocol_edit"),
    path("protocols/<int:pk>/download/", views.protocol_download, name="protocol_download"),

    path("reports/", views.report_list, name="report_list"),
    path("reports/new/", views.report_form, name="report_new"),
    path("reports/<int:pk>/edit/", views.report_form, name="report_edit"),
    path("reports/<int:pk>/download/", views.report_download, name="report_download"),

    path("documents/<int:pk>/", views.document_download, name="document_download"),

    path("tasks/", views.task_list, name="task_list"),
    path("tasks/new/", views.task_form, name="task_new"),
    path("tasks/<int:pk>/edit/", views.task_form, name="task_edit"),
    path("tasks/<int:pk>/toggle/", views.task_toggle, name="task_toggle"),

    path("projects/", views.project_list, name="project_list"),
    path("mailing/", views.mailing, name="mailing"),
]
