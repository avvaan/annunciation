import time

from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import get_language
from django.views.decorators.csrf import ensure_csrf_cookie

from . import offerings
from .dates import next_liturgy_day, sorokoust_span
from .forms import CommemorationForm, NewcomerForm, ServiceRequestForm
from .models import Commemoration, CommemorationBatch, ServiceRequest
from .newcomers import notify_new_newcomer
from .service_requests import notify_new_request
# Письмо канцелярии о записке. Импорт оставлен здесь нарочно: у донора
# функция жила в main.views, и другие участки могут звать её отсюда.
from .services import notify_commemoration  # noqa: F401

SESSION_NOTE = offerings.SESSION_KEY
SESSION_REQUEST = "last_service_request"


@ensure_csrf_cookie
def submit(request):
    """Подача записки с сайта."""
    if request.method == "POST":
        form = CommemorationForm(request.POST)
        if form.is_valid():
            note = form.save(commit=False)
            note.language = get_language() or ""
            if note.kind == Commemoration.Kind.SOROKOUST:
                # Срок сорокоуста называют человеку при подаче — значит,
                # с этого дня он и считается.
                note.first_service_date, note.last_service_date = sorokoust_span()
            note.save()
            notify_commemoration(note, request=request)
            # Человек только что доверил приходу имена своих живых и усопших.
            # Возвращать его к пустой форме с полоской «принято» — значит
            # ответить на это как на подписку в рассылку. Ему нужно увидеть
            # свои имена и узнать, когда их прочтут.
            request.session[SESSION_NOTE] = note.pk
            return redirect("commemorations:accepted", pk=note.pk)
    else:
        form = CommemorationForm(initial={"form_timestamp": str(time.time())})

    first, last = sorokoust_span()
    return render(request, "commemorations/submit.html", {
        "form": form,
        "sorokoust_liturgies": Commemoration.SOROKOUST_LITURGIES,
        "sorokoust_first": first,
        "sorokoust_last": last,
        **offerings.page_context(),
    })


@ensure_csrf_cookie
def accepted(request, pk):
    """Подтверждение: имена, как они записаны, и дата ближайшей литургии.

    Открыть можно только ту записку, которую подали в этой сессии: адрес
    вида /commemorations/12/ иначе позволил бы перебором читать чужие
    списки имён вместе с контактами подавшего.
    """
    if request.session.get(SESSION_NOTE) != pk:
        raise Http404
    note = get_object_or_404(Commemoration, pk=pk)
    note_offerings = list(note.offerings.all())
    context = {
        "note": note,
        "note_offerings": note_offerings,
        "next_liturgy": next_liturgy_day(),
        "offering": None,
    }
    if not note_offerings:
        context.update(offerings.page_context(note=note))
    return render(request, "commemorations/accepted.html", context)


def accepted_latest(request):
    """Куда ведёт скрипт оплаты после успешного пожертвования: записку
    создала оплата, и её номер знает только сессия."""
    pk = request.session.get(SESSION_NOTE)
    if pk and Commemoration.objects.filter(pk=pk).exists():
        return redirect("commemorations:accepted", pk=pk)
    return redirect("commemorations:submit")


def batch_pdf(request, pk):
    """Готовая пачка лежит вне MEDIA_ROOT — отдаём её только сотрудникам."""
    if not (request.user.is_authenticated and request.user.is_staff):
        raise Http404
    batch = CommemorationBatch.objects.filter(pk=pk).first()
    if not batch or not batch.pdf_file:
        raise Http404
    return FileResponse(
        batch.pdf_file.open("rb"),
        as_attachment=True,
        filename=f"zapiski-{batch.pk}.pdf",
    )


# ── заявки на требы ─────────────────────────────────────────────────────────

# Ссылки со страницы «Требы» несут якорь требы (house-blessing), а форма
# знает виды заявок (house_blessing): принимаем и то и другое.
def _service_type_from_query(value):
    value = (value or "").strip().replace("-", "_")
    return value if value in ServiceRequest.ServiceType.values else None


@ensure_csrf_cookie
def service_request(request):
    """Просьба о требе: молебен, панихида, освящение дома и прочее."""
    if request.method == "POST":
        form = ServiceRequestForm(request.POST)
        if form.is_valid():
            sr = form.save(commit=False)
            sr.language = get_language() or ""
            sr.save()
            notify_new_request(sr, request)
            request.session[SESSION_REQUEST] = sr.pk
            return redirect("requests:service_request_sent")
    else:
        initial = {}
        chosen = _service_type_from_query(request.GET.get("type"))
        if chosen:
            initial["service_type"] = chosen
        form = ServiceRequestForm(initial=initial)

    return render(request, "commemorations/service_request.html", {
        "form": form,
        "address_types": list(ServiceRequest.ADDRESS_TYPES),
        "names_types": list(ServiceRequest.NAMES_TYPES),
    })


def service_request_sent(request):
    """Подтверждение заявки — только той, что подана в этой сессии."""
    pk = request.session.get(SESSION_REQUEST)
    sr = ServiceRequest.objects.filter(pk=pk).first() if pk else None
    if sr is None:
        return redirect("requests:service_request")
    return render(request, "commemorations/service_request_sent.html", {"sr": sr})


# ── карточка гостя ──────────────────────────────────────────────────────────

@ensure_csrf_cookie
def newcomer(request):
    """Карточка гостя: человек впервые в приходе оставляет контакты."""
    if request.method == "POST":
        form = NewcomerForm(request.POST)
        if form.is_valid():
            record = form.save(commit=False)
            record.language = get_language() or ""
            record.save()
            notify_new_newcomer(record, request)
            return redirect("requests:newcomer_thanks")
    else:
        form = NewcomerForm()
    return render(request, "commemorations/newcomer.html", {"form": form})


def newcomer_thanks(request):
    return render(request, "commemorations/newcomer_thanks.html")
