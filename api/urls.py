from django.urls import path

from . import views

app_name = "api"

urlpatterns = [
    path("", views.index, name="index"),
    path("today/", views.today, name="today"),
    path("services/", views.services, name="services"),
    path("announcements/", views.announcements, name="announcements"),
    path("news/", views.news, name="news"),
    path("news/<slug:slug>/", views.news_detail, name="news_detail"),
    path("parish/", views.parish, name="parish"),
    path("service-types/", views.service_types, name="service_types"),
    path("commemorations/", views.commemorations, name="commemorations"),
    path("service-requests/", views.service_requests, name="service_requests"),
    path("devices/", views.devices, name="devices"),
]
