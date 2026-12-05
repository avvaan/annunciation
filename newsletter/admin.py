import csv

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html as html_format

from .ai_utils import CampaignAIError, ai_enabled, generate_campaign
from .email_utils import (
    CampaignNotDraft,
    campaign_recipients,
    deliver_campaign,
    publish_campaign_to_blog,
    render_campaign_html,
    send_test_email,
    site_base_url,
    test_subject,
)
from .forms import TestEmailForm
from .html_format import format_html
from .models import CampaignSend, EmailCampaign, Subscriber


@admin.register(Subscriber)
class SubscriberAdmin(admin.ModelAdmin):
    list_display = ["email", "name", "is_active", "subscribed_at"]
    list_filter = ["is_active"]
    search_fields = ["email", "name"]
    readonly_fields = ["confirmation_token", "unsubscribe_token", "subscribed_at", "confirmed_at"]
    fieldsets = (
        (None, {"fields": ("email", "name", "is_active")}),
        ("Служебное", {"fields": ("subscribed_at", "confirmed_at", "confirmation_token", "unsubscribe_token"),
                        "classes": ("collapse",)}),
    )
    actions = ["export_csv"]

    @admin.action(description="Экспортировать выбранных в CSV")
    def export_csv(self, request, queryset):
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="subscribers.csv"'
        writer = csv.writer(response)
        writer.writerow(["email", "name", "is_active", "subscribed_at"])
        for s in queryset:
            writer.writerow([s.email, s.name, s.is_active, s.subscribed_at])
        return response


# ── Campaigns ─────────────────────────────────────────────────────────────────

class HtmlSourceTextarea(forms.Textarea):
    """The campaign's HTML, shown one block-level tag per indented line.

    AI drafts arrive as a single line; laying them out on display means the
    next save stores the readable version too.
    """

    def format_value(self, value):
        return format_html(super().format_value(value))


HTML_SOURCE_STYLE = (
    "width:100%;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"
    '"Liberation Mono",monospace;font-size:13px;line-height:1.5;'
    "white-space:pre-wrap;overflow-wrap:anywhere;tab-size:2;"
)


class CampaignSendInline(admin.TabularInline):
    model = CampaignSend
    extra = 0
    fields = ["email", "sent_at", "success", "error"]
    readonly_fields = ["email", "sent_at", "success", "error"]
    can_delete = False
    verbose_name_plural = "Кому отправлено"

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(EmailCampaign)
class EmailCampaignAdmin(admin.ModelAdmin):
    list_display = ["title", "subject", "status", "total_sent", "total_failed", "created_at", "sent_at"]
    list_filter = ["status"]
    search_fields = ["title", "subject"]
    readonly_fields = ["status", "created_at", "updated_at", "sent_at", "total_sent", "total_failed", "blog_post_link"]
    inlines = [CampaignSendInline]
    actions = ["resume_stuck_send"]
    change_form_template = "admin/newsletter/emailcampaign/change_form.html"
    change_list_template = "admin/newsletter/emailcampaign/change_list.html"

    fieldsets = (
        ("Письмо", {
            "fields": ("title", "subject", "preheader"),
        }),
        ("Содержание", {
            "fields": ("html_content",),
            "description": "HTML письма, по одному блоку на строку. Достаточно абзацев "
                           "&lt;p&gt; и заголовков &lt;h2&gt; — при отправке письмо само "
                           "окажется в оформленной карточке прихода с адресом и ссылкой "
                           "для отписки. Ниже — как его увидят получатели.",
        }),
        ("Блог", {
            "fields": ("publish_to_blog", "blog_post_link"),
        }),
        ("Отправка", {
            "classes": ("collapse",),
            "fields": ("status", "created_at", "updated_at", "sent_at", "total_sent", "total_failed"),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        formfield = super().formfield_for_dbfield(db_field, request, **kwargs)
        # The email body is the campaign's raw HTML, edited in a plain
        # monospace textarea (with the live preview below) rather than a
        # WYSIWYG editor: a rich editor rewrites complete e-mail documents —
        # wraps tables in <figure>, strips <html>/<head>/<style> — and breaks
        # the layout. Kept verbatim, it renders exactly as written.
        if db_field.name == "html_content":
            formfield.widget = HtmlSourceTextarea(attrs={
                "rows": 24, "spellcheck": "false", "style": HTML_SOURCE_STYLE,
            })
            formfield.required = False
        return formfield

    @admin.display(description="Запись в блоге")
    def blog_post_link(self, obj):
        post = getattr(obj, "blog_post", None) if obj and obj.pk else None
        if not post:
            return "—"
        return html_format('<a href="{}">{}</a>', post.get_absolute_url(), post.title)

    @admin.action(description="Возобновить прерванную отправку (вернуть в черновики)")
    def resume_stuck_send(self, request, queryset):
        """A send runs inside the web request. If the server restarted in the
        middle, the campaign stays "sending" for good; back to draft, the next
        Send skips everyone already processed and mails only the rest."""
        count = queryset.filter(status=EmailCampaign.STATUS_SENDING).update(
            status=EmailCampaign.STATUS_DRAFT)
        self.message_user(
            request,
            f"Возвращено в черновики: {count}. Нажмите «Отправить» — письмо уйдёт "
            "только тем, кому ещё не отправлялось.",
            messages.SUCCESS if count else messages.WARNING,
        )

    def get_urls(self):
        urls = super().get_urls()
        view = self.admin_site.admin_view
        custom = [
            path("<int:campaign_id>/send/", view(self.send_view),
                 name="newsletter_emailcampaign_send"),
            path("<int:campaign_id>/test/", view(self.test_view),
                 name="newsletter_emailcampaign_test"),
            path("<int:campaign_id>/preview/", view(self.preview_view),
                 name="newsletter_emailcampaign_preview"),
            path("<int:campaign_id>/publish-blog/", view(self.publish_blog_view),
                 name="newsletter_emailcampaign_publish_blog"),
            path("preview/", view(self.live_preview_view),
                 name="newsletter_emailcampaign_live_preview"),
            path("generate/", view(self.generate_view),
                 name="newsletter_emailcampaign_generate"),
        ]
        return custom + urls

    def _context(self, request, **extra):
        return {**self.admin_site.each_context(request), "opts": self.model._meta, **extra}

    def _campaign(self, request, campaign_id, perm="change"):
        campaign = get_object_or_404(EmailCampaign, pk=campaign_id)
        allowed = (self.has_change_permission(request, campaign) if perm == "change"
                   else self.has_view_permission(request, campaign))
        if not allowed:
            raise PermissionDenied
        return campaign

    # ── Draft with AI ─────────────────────────────────────────────────────────

    def generate_view(self, request):
        """GET shows the prompt box. POST sends the prompt to Claude, creates
        a draft from the result and opens it, so a person can preview, correct
        and send it."""
        if not self.has_add_permission(request):
            raise PermissionDenied
        prompt = ""
        if request.method == "POST":
            prompt = request.POST.get("prompt", "")
            try:
                draft = generate_campaign(prompt)
            except CampaignAIError as exc:
                self.message_user(request, str(exc), messages.ERROR)
            else:
                campaign = EmailCampaign.objects.create(
                    title=draft["title"][:200] or "Черновик от ИИ",
                    subject=draft["subject"][:200] or draft["title"][:200],
                    preheader=draft["preheader"][:200],
                    html_content=format_html(draft["html_content"]),
                    status=EmailCampaign.STATUS_DRAFT,
                )
                self.message_user(
                    request,
                    "Черновик готов. Проверьте текст, даты и время, отправьте себе "
                    "тестовое письмо — и только потом рассылку.",
                    messages.SUCCESS,
                )
                return HttpResponseRedirect(
                    reverse("admin:newsletter_emailcampaign_change", args=[campaign.pk]))
        return render(request, "admin/newsletter/emailcampaign/generate.html", self._context(
            request, title="Черновик рассылки с помощью ИИ", ai_enabled=ai_enabled(), prompt=prompt,
        ))

    # ── Send ──────────────────────────────────────────────────────────────────

    def send_view(self, request, campaign_id):
        campaign = self._campaign(request, campaign_id)
        change_url = reverse("admin:newsletter_emailcampaign_change", args=[campaign.pk])

        if campaign.status == EmailCampaign.STATUS_SENT:
            self.message_user(request, f"«{campaign.title}» уже отправлена.", messages.WARNING)
            return HttpResponseRedirect(change_url)
        if campaign.status == EmailCampaign.STATUS_SENDING:
            self.message_user(
                request,
                f"«{campaign.title}» уже отправляется. Если отправка прервалась, верните "
                "рассылку в черновики действием в списке рассылок.",
                messages.WARNING,
            )
            return HttpResponseRedirect(change_url)
        if not campaign.html_content.strip():
            self.message_user(request, "Отправлять нечего: в письме нет текста.", messages.ERROR)
            return HttpResponseRedirect(change_url)

        recipients = campaign_recipients().count()

        if request.method == "POST":
            # deliver_campaign: claim the draft → send_campaign → back to draft
            # on error. The campaign API's send endpoint calls the same function.
            try:
                sent, failed = deliver_campaign(campaign, base_url=site_base_url(request))
            except CampaignNotDraft:
                self.message_user(request, "Эту рассылку уже отправляют.", messages.WARNING)
            except Exception as exc:
                self.message_user(request, f"Ошибка отправки: {exc}. Рассылка снова в черновиках.",
                                  messages.ERROR)
            else:
                level = messages.SUCCESS if failed == 0 else messages.WARNING
                self.message_user(request, f"Рассылка отправлена: доставлено {sent}, ошибок {failed}.", level)
            return HttpResponseRedirect(change_url)

        already = campaign.sends.count()
        return render(request, "admin/newsletter/emailcampaign/send_confirm.html", self._context(
            request, title=f"Отправка рассылки: {campaign.title}", campaign=campaign,
            active_count=recipients, already_processed=already,
        ))

    def test_view(self, request, campaign_id):
        campaign = self._campaign(request, campaign_id)
        change_url = reverse("admin:newsletter_emailcampaign_change", args=[campaign.pk])
        if request.method == "POST":
            form = TestEmailForm(request.POST)
            if not campaign.html_content.strip():
                self.message_user(request, "Отправлять нечего: в письме нет текста.", messages.ERROR)
                return HttpResponseRedirect(change_url)
            if form.is_valid():
                to = form.cleaned_data["to"]
                try:
                    send_test_email(campaign, to, base_url=site_base_url(request))
                except Exception as exc:
                    self.message_user(request, f"Тестовое письмо не отправлено: {exc}", messages.ERROR)
                else:
                    self.message_user(request, f"Тестовое письмо отправлено на {to}.", messages.SUCCESS)
                    return HttpResponseRedirect(change_url)
        else:
            form = TestEmailForm(initial={"to": request.user.email})
        return render(request, "admin/newsletter/emailcampaign/test_send.html", self._context(
            request, title=f"Тестовое письмо: {campaign.title}", campaign=campaign, form=form,
            subject=test_subject(campaign),
        ))

    # ── Preview ───────────────────────────────────────────────────────────────

    def _preview_response(self, request, html):
        rendered = render_campaign_html(html, base_url=site_base_url(request), unsubscribe_url="#")
        if not rendered.strip():
            rendered = ('<p style="font-family:sans-serif;color:#666;padding:40px;">'
                        "Пока нечего показать — напишите текст письма.</p>")
        response = HttpResponse(rendered)
        # The preview is admin content; never let another site frame it.
        response["X-Frame-Options"] = "SAMEORIGIN"
        return response

    def preview_view(self, request, campaign_id):
        """The saved version, as recipients will see it."""
        campaign = self._campaign(request, campaign_id, perm="view")
        return self._preview_response(request, campaign.html_content)

    def live_preview_view(self, request):
        """The textarea's current HTML, rendered as it would be sent — the
        editor's live preview POSTs here, so the page and the mail share one
        renderer instead of a JavaScript copy of it."""
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if not (self.has_add_permission(request) or self.has_change_permission(request)):
            raise PermissionDenied
        return self._preview_response(request, request.POST.get("html", ""))

    # ── Blog ──────────────────────────────────────────────────────────────────

    def publish_blog_view(self, request, campaign_id):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        campaign = self._campaign(request, campaign_id)
        change_url = reverse("admin:newsletter_emailcampaign_change", args=[campaign.pk])
        if campaign.status != EmailCampaign.STATUS_SENT:
            self.message_user(request, "В блог попадают только отправленные рассылки.", messages.WARNING)
            return HttpResponseRedirect(change_url)
        post, created = publish_campaign_to_blog(campaign)
        if created:
            self.message_user(request, f"Запись «{post.title}» опубликована в блоге.", messages.SUCCESS)
        else:
            self.message_user(request, f"Эта рассылка уже есть в блоге: «{post.title}».", messages.WARNING)
        return HttpResponseRedirect(change_url)
