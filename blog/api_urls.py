"""The blog publish API, mounted at ``/blog/api/`` outside ``i18n_patterns``
— a script has no use for an ``/en/`` twin."""
from django.urls import path

from .views import publish_api

app_name = "blog_api"

urlpatterns = [
    path("publish/", publish_api, name="publish"),
]
