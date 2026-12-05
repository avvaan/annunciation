from django.urls import path

from .views import BlogListView, BlogPostDetailView

app_name = "blog"

urlpatterns = [
    path("", BlogListView.as_view(), name="list"),
    path("<slug:slug>/", BlogPostDetailView.as_view(), name="post"),
]
