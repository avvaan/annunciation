from django.urls import path

from .views import SermonDetailView, SermonListView

app_name = "sermons"

urlpatterns = [
    path("", SermonListView.as_view(), name="list"),
    path("<slug:slug>/", SermonDetailView.as_view(), name="post"),
]
