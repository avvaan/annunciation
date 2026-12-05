import logging

from django.contrib import messages
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt

from .email_utils import send_confirmation_email
from .forms import SubscribeForm
from .models import Subscriber

logger = logging.getLogger(__name__)

# One confirmation letter per address per this many seconds: the form is
# public, and without a limit it could be used to flood a stranger's inbox.
CONFIRMATION_RESEND_SECONDS = 10 * 60


def _send_confirmation_once(subscriber, request):
    if not cache.add(f"newsletter:confirm-sent:{subscriber.pk}", 1, CONFIRMATION_RESEND_SECONDS):
        return
    try:
        send_confirmation_email(subscriber, request)
    except Exception:
        logger.exception("Newsletter: confirmation e-mail to subscriber %s failed", subscriber.pk)


def subscribe(request):
    if request.method == "POST":
        form = SubscribeForm(request.POST)
        if form.is_valid():
            email = form.cleaned_data["email"]
            name = form.cleaned_data["name"]
            subscriber = Subscriber.objects.filter(email__iexact=email).first()
            if subscriber is None:
                subscriber = Subscriber.objects.create(email=email, name=name)
                _send_confirmation_once(subscriber, request)
            elif not subscriber.is_active:
                # Not confirmed yet, or unsubscribed earlier: a new letter.
                if name and name != subscriber.name:
                    subscriber.name = name
                    subscriber.save(update_fields=["name"])
                _send_confirmation_once(subscriber, request)
            # An active subscriber gets nothing new — and the same answer as
            # everyone, so the form does not tell who is subscribed.
            messages.success(request, _(
                "Спасибо! Проверьте почту: если подписка ещё не подтверждена, "
                "мы прислали письмо со ссылкой для подтверждения."
            ))
            return redirect("newsletter:subscribe")
    else:
        form = SubscribeForm()
    return render(request, "newsletter/subscribe.html", {"form": form})


def confirm(request, token):
    subscriber = get_object_or_404(Subscriber, confirmation_token=token)
    if not subscriber.is_active:
        subscriber.is_active = True
        subscriber.confirmed_at = timezone.now()
        subscriber.save(update_fields=["is_active", "confirmed_at"])
    messages.success(request, _("Подписка подтверждена. Спасибо!"))
    return redirect("newsletter:subscribe")


# Exempt from CSRF on purpose: the secret is the token in the address, and
# mail clients' one-click unsubscribe (RFC 8058, the List-Unsubscribe-Post
# header every campaign carries) is a cookieless POST to this same link.
@csrf_exempt
def unsubscribe(request, token):
    """GET shows a button; only the POST unsubscribes.

    A link that acted on GET would be "clicked" by every mail scanner and
    crawler that opens it (St Nina learnt this the hard way), cancelling a
    subscription nobody asked to cancel.
    """
    subscriber = get_object_or_404(Subscriber, unsubscribe_token=token)
    if request.method == "POST":
        if subscriber.is_active:
            subscriber.is_active = False
            subscriber.save(update_fields=["is_active"])
        return render(request, "newsletter/unsubscribe.html", {"subscriber": subscriber, "done": True})
    return render(request, "newsletter/unsubscribe.html", {"subscriber": subscriber, "done": False})
