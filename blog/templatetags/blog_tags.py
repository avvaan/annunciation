"""Template helpers for pages outside the blog — the home page above all.

    {% load blog_tags %}
    {% latest_sermons 3 as sermons %}
    {% for post in sermons %}<a href="{{ post.get_absolute_url }}">{{ post.title }}</a>{% endfor %}

``latest_posts`` is the same for the blog (sermons left out). Both return
only what the public sees: published and not dated ahead.
"""
from django import template

from blog.models import BlogPost

register = template.Library()


@register.simple_tag
def latest_sermons(count=3):
    return list(BlogPost.objects.published().sermons()[:count])


@register.simple_tag
def latest_posts(count=3):
    return list(BlogPost.objects.published().posts()[:count])
