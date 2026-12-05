"""URLs for the public Videos section, mounted at /videos/ (and /en/videos/).

Kept apart from gallery/urls.py, which is mounted under /gallery/ — the videos
are their own section of the site, not a page inside the photo gallery.
"""
from django.urls import path

from . import views

app_name = "videos"

urlpatterns = [
    path("", views.video_list, name="list"),
    # Before the slug pattern, which would otherwise take it for a video;
    # Video.save() keeps `talks` out of the slugs for the same reason.
    path("talks/", views.video_talks, name="talks"),
    path("<slug:slug>/", views.video_detail, name="detail"),
]
