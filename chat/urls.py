from django.urls import path

from . import views

app_name = "chat"

urlpatterns = [
    path("history/", views.history, name="history"),
    path("send/", views.send, name="send"),
]
