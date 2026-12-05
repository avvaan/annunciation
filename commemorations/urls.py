from django.urls import path

from . import views

app_name = "commemorations"

urlpatterns = [
    path("", views.submit, name="submit"),
    path("<int:pk>/accepted/", views.accepted, name="accepted"),
    path("accepted/", views.accepted_latest, name="accepted_latest"),
    path("batch/<int:pk>/pdf/", views.batch_pdf, name="batch_pdf"),
]
