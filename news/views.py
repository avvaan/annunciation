from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, render

from .models import NewsPost

PER_PAGE = 10


def news_list(request):
    page = Paginator(NewsPost.objects.published(), PER_PAGE).get_page(request.GET.get("page"))
    return render(request, "news/list.html", {"page": page, "posts": page.object_list})


def news_detail(request, slug):
    # Staff see a draft (or a post dated in the future) before it goes out,
    # with a note on the page; everyone else gets a 404 until it is live.
    qs = NewsPost.objects.all() if request.user.is_staff else NewsPost.objects.published()
    post = get_object_or_404(qs, slug=slug)
    recent = NewsPost.objects.published().exclude(pk=post.pk)[:3]
    return render(request, "news/detail.html", {"post": post, "recent": recent})
