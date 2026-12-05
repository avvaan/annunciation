from django.urls import path

from . import views

app_name = "gallery"

urlpatterns = [
    path("", views.gallery_list, name="list"),
    # Before the slug pattern, which would otherwise take it for an album;
    # Album.save() keeps `upload` out of the slugs for the same reason.
    path("upload/", views.upload_photos, name="upload"),
    path("upload/thanks/", views.upload_thanks, name="upload_thanks"),
    path("<slug:slug>/", views.gallery_album, name="album"),
]
