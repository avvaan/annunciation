"""Newsletter: subscribing (double opt-in, bot screening), rendering and
sending campaigns, the admin editor and AI drafting. No real mail (the test
runner's locmem backend) and no real Claude (anthropic.Anthropic is mocked)."""
import time
from unittest import mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core import mail, signing
from django.core.cache import cache
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from blog.models import BlogPost
from core.models import SiteSettings

from .ai_utils import CampaignAIError, generate_campaign
from .email_utils import (
    CampaignNotDraft,
    absolutize_email_html,
    deliver_campaign,
    render_campaign_html,
    send_campaign,
)
from .forms import _TS_SALT
from .models import CampaignSend, EmailCampaign, Subscriber

PLAIN_STATIC = override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})


def signed_ts(seconds_ago=60):
    return signing.dumps(int(time.time()) - seconds_ago, salt=_TS_SALT)


# ── Subscribing ───────────────────────────────────────────────────────────────

@override_settings(SITE_URL="https://example.org")
class SubscribeTests(TestCase):
    url = "/newsletter/"

    def setUp(self):
        cache.clear()

    def submit(self, email="reader@example.org", name="Мария", **extra):
        data = {"email": email, "name": name, "website": "", "ts": signed_ts()}
        data.update(extra)
        return self.client.post(self.url, data, follow=True)

    def test_page_renders_the_screening_fields(self):
        r = self.client.get(self.url)
        self.assertContains(r, 'name="ts"')
        self.assertContains(r, 'class="honeypot-wrap"')
        self.assertContains(r, 'name="website"')

    def test_new_address_gets_one_confirmation_letter(self):
        r = self.submit(email="Reader@Example.org ")
        self.assertRedirects(r, self.url)
        self.assertContains(r, "Проверьте почту")
        subscriber = Subscriber.objects.get()
        self.assertEqual(subscriber.email, "reader@example.org")
        self.assertEqual(subscriber.name, "Мария")
        self.assertFalse(subscriber.is_active)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["reader@example.org"])
        self.assertIn(f"https://example.org/newsletter/confirm/{subscriber.confirmation_token}/",
                      mail.outbox[0].body)

    def test_honeypot_is_refused(self):
        r = self.submit(website="http://spam.example")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Не удалось принять заявку")
        self.assertFalse(Subscriber.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_too_fast_missing_and_forged_timestamps_are_refused(self):
        for ts in (signed_ts(seconds_ago=0), "", "123", signing.dumps(0, salt="other")):
            with self.subTest(ts=ts):
                r = self.submit(ts=ts)
                self.assertEqual(r.status_code, 200)
        self.assertFalse(Subscriber.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_an_expired_page_asks_to_send_again(self):
        with mock.patch("django.core.signing.time.time", return_value=time.time() - 13 * 3600):
            old = signing.dumps(int(time.time()) - 13 * 3600, salt=_TS_SALT)
        r = self.submit(ts=old)
        self.assertContains(r, "слишком долго")
        self.assertFalse(Subscriber.objects.exists())

    def test_an_active_subscriber_gets_nothing_and_the_same_answer(self):
        Subscriber.objects.create(email="reader@example.org", is_active=True)
        r = self.submit()
        self.assertContains(r, "Проверьте почту")
        self.assertEqual(mail.outbox, [])
        self.assertEqual(Subscriber.objects.count(), 1)

    def test_confirmation_letters_are_throttled(self):
        self.submit()
        self.submit()
        self.assertEqual(len(mail.outbox), 1)
        cache.clear()  # ten minutes later
        self.submit(name="Мария Ивановна")
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(Subscriber.objects.get().name, "Мария Ивановна")

    def test_confirm_activates(self):
        subscriber = Subscriber.objects.create(email="reader@example.org")
        r = self.client.get(f"/newsletter/confirm/{subscriber.confirmation_token}/", follow=True)
        self.assertContains(r, "Подписка подтверждена")
        subscriber.refresh_from_db()
        self.assertTrue(subscriber.is_active)
        self.assertIsNotNone(subscriber.confirmed_at)

    def test_unsubscribe_needs_a_post_and_takes_one_click_without_csrf(self):
        subscriber = Subscriber.objects.create(email="reader@example.org", is_active=True)
        url = f"/newsletter/unsubscribe/{subscriber.unsubscribe_token}/"
        page = self.client.get(url)
        self.assertContains(page, "Отписаться")
        self.assertContains(page, 'content="noindex, nofollow"')
        subscriber.refresh_from_db()
        self.assertTrue(subscriber.is_active)  # a link scanner opening it changes nothing

        # RFC 8058 one-click: a cookieless POST from the mail client.
        r = Client(enforce_csrf_checks=True).post(url, {"List-Unsubscribe": "One-Click"})
        self.assertEqual(r.status_code, 200)
        subscriber.refresh_from_db()
        self.assertFalse(subscriber.is_active)
        self.assertEqual(self.client.get("/newsletter/unsubscribe/00000000-0000-0000-0000-000000000000/").status_code, 404)


# ── Rendering ─────────────────────────────────────────────────────────────────

class AbsolutizeTests(SimpleTestCase):
    @override_settings(SITE_URL="https://example.org/")
    def test_rewrites_root_relative_urls_only(self):
        result = absolutize_email_html(
            '<a href="/schedule/">Расписание</a>'
            '<img src="/media/newsletter/photo.jpg">'
            '<a href="{{unsubscribe_url}}">Отписаться</a>'
            '<a href="mailto:office@example.org">Почта</a>'
            '<img src="//cdn.example.org/photo.jpg">'
        )
        self.assertIn('href="https://example.org/schedule/"', result)
        self.assertIn('src="https://example.org/media/newsletter/photo.jpg"', result)
        self.assertIn('href="{{unsubscribe_url}}"', result)
        self.assertIn('href="mailto:office@example.org"', result)
        self.assertIn('src="//cdn.example.org/photo.jpg"', result)


@override_settings(SITE_URL="https://example.org")
class RenderTests(TestCase):
    def setUp(self):
        site = SiteSettings.get_solo()
        site.parish_name = "Тестовый приход"
        site.city = "Тестоград"
        site.save()

    def test_bare_fragment_goes_into_the_branded_card(self):
        result = render_campaign_html('<p>Дорогие братья и сёстры, см. <a href="/schedule/">расписание</a>.</p>')
        self.assertIn("<!DOCTYPE html>", result)
        self.assertIn("max-width:600px", result)
        self.assertIn("background:#15375f", result)  # the site's --deep band
        self.assertIn("Тестовый приход", result)
        self.assertIn("Тестоград", result)
        self.assertIn('href="https://example.org/schedule/"', result)
        self.assertIn("{{unsubscribe_url}}", result)  # left for the sender

    def test_own_600px_layout_is_made_fluid_and_not_carded(self):
        result = render_campaign_html('<table width="600" style="width:600px"><tr><td>Content</td></tr></table>')
        self.assertIn('width="100%"', result)
        self.assertIn("max-width:600px", result)
        self.assertNotIn("background:#15375f", result)

    def test_full_document_keeps_its_layout_and_gets_a_viewport(self):
        result = render_campaign_html("<html><head></head><body><p>Hi</p></body></html>")
        self.assertIn('name="viewport"', result)
        self.assertNotIn("Тестовый приход", result)

    def test_unsubscribe_url_is_filled_for_previews(self):
        self.assertNotIn("{{unsubscribe_url}}", render_campaign_html("<p>x</p>", unsubscribe_url="#"))


# ── Sending ───────────────────────────────────────────────────────────────────

@override_settings(SITE_URL="https://example.org")
class SendCampaignTests(TestCase):
    def setUp(self):
        self.a = Subscriber.objects.create(email="a@example.org", is_active=True)
        self.b = Subscriber.objects.create(email="b@example.org", is_active=True)
        Subscriber.objects.create(email="pending@example.org", is_active=False)

    def campaign(self, **fields):
        defaults = dict(title="Неделя", subject="Богослужения на неделе",
                        preheader="Ждём вас <в субботу>.", html_content='<p><a href="/schedule/">Расписание</a></p>',
                        publish_to_blog=False)
        defaults.update(fields)
        return EmailCampaign.objects.create(**defaults)

    def test_each_active_subscriber_gets_a_personal_message(self):
        campaign = self.campaign()
        sent, failed = deliver_campaign(campaign)
        self.assertEqual((sent, failed), (2, 0))
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ["a@example.org", "b@example.org"])
        message = next(m for m in mail.outbox if m.to == ["a@example.org"])
        unsubscribe = f"https://example.org/newsletter/unsubscribe/{self.a.unsubscribe_token}/"
        self.assertEqual(message.subject, "Богослужения на неделе")
        self.assertEqual(message.content_subtype, "html")
        self.assertIn(unsubscribe, message.body)
        self.assertNotIn(str(self.b.unsubscribe_token), message.body)
        self.assertNotIn("{{unsubscribe_url}}", message.body)
        self.assertIn('href="https://example.org/schedule/"', message.body)
        self.assertIn('<div data-preheader="true"', message.body)
        self.assertIn("Ждём вас &lt;в субботу&gt;.", message.body)
        self.assertEqual(message.extra_headers["List-Unsubscribe"], f"<{unsubscribe}>")
        self.assertEqual(message.extra_headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_SENT)
        self.assertEqual((campaign.total_sent, campaign.total_failed), (2, 0))
        self.assertIsNotNone(campaign.sent_at)
        self.assertEqual(CampaignSend.objects.filter(campaign=campaign, success=True).count(), 2)

    def test_a_full_document_without_the_placeholder_gets_an_unsubscribe_line(self):
        campaign = self.campaign(html_content="<html><body><p>Своё письмо</p></body></html>")
        deliver_campaign(campaign)
        body = mail.outbox[0].body
        self.assertIn("/newsletter/unsubscribe/", body)
        self.assertLess(body.index("/newsletter/unsubscribe/"), body.index("</body>"))

    def test_a_campaign_is_sent_once(self):
        campaign = self.campaign()
        deliver_campaign(campaign)
        with self.assertRaises(CampaignNotDraft):
            deliver_campaign(campaign)
        self.assertEqual(len(mail.outbox), 2)

    def test_a_stale_copy_cannot_send_a_campaign_already_claimed(self):
        campaign = self.campaign()
        stale = EmailCampaign.objects.get(pk=campaign.pk)  # loaded as a draft
        EmailCampaign.objects.filter(pk=campaign.pk).update(status=EmailCampaign.STATUS_SENDING)
        with self.assertRaises(CampaignNotDraft):
            deliver_campaign(stale)
        self.assertEqual(mail.outbox, [])

    def test_an_error_puts_it_back_to_draft(self):
        campaign = self.campaign()
        with mock.patch("newsletter.email_utils.send_campaign", side_effect=RuntimeError("smtp down")):
            with self.assertRaises(RuntimeError):
                deliver_campaign(campaign)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)

    def test_a_resumed_send_skips_who_already_got_it(self):
        campaign = self.campaign(status=EmailCampaign.STATUS_SENDING)
        CampaignSend.objects.create(campaign=campaign, email="a@example.org", subscriber=self.a, success=True)
        sent, failed = send_campaign(campaign)
        self.assertEqual((sent, failed), (1, 0))
        self.assertEqual([m.to for m in mail.outbox], [["b@example.org"]])
        campaign.refresh_from_db()
        self.assertEqual(campaign.total_sent, 2)  # the whole mailing

    def test_one_failed_address_does_not_stop_the_rest(self):
        campaign = self.campaign()
        real_send = mail.EmailMessage.send

        def flaky(message, *args, **kwargs):
            if message.to == ["a@example.org"]:
                raise OSError("mailbox unavailable")
            return real_send(message, *args, **kwargs)

        with mock.patch("django.core.mail.EmailMessage.send", flaky):
            sent, failed = deliver_campaign(campaign)
        self.assertEqual((sent, failed), (1, 1))
        self.assertIn("mailbox unavailable", CampaignSend.objects.get(email="a@example.org").error)

    def test_a_sent_campaign_is_published_to_the_blog(self):
        campaign = self.campaign(subject="Праздник Благовещения", publish_to_blog=True,
                                 html_content='<p>Текст</p><img src="/media/newsletter/images/a.jpg">')
        deliver_campaign(campaign)
        post = BlogPost.objects.get(campaign=campaign)
        self.assertEqual(post.slug, "prazdnik-blagoveshcheniya")
        self.assertEqual(post.body_format, BlogPost.FORMAT_EMAIL)
        self.assertEqual(post.title_ru, "Праздник Благовещения")
        self.assertEqual(post.excerpt_ru, "Ждём вас <в субботу>.")
        self.assertEqual(post.featured_image_url, "https://example.org/media/newsletter/images/a.jpg")
        self.assertTrue(post.is_live)
        page = self.client.get(post.get_absolute_url())
        self.assertContains(page, "<iframe")
        self.assertNotIn(str(self.a.unsubscribe_token), page.content.decode())

        # A second campaign with the same subject gets its own address.
        again = self.campaign(subject="Праздник Благовещения", publish_to_blog=True)
        deliver_campaign(again)
        self.assertEqual(BlogPost.objects.get(campaign=again).slug, "prazdnik-blagoveshcheniya-2")

    def test_the_blog_failing_never_breaks_a_send(self):
        campaign = self.campaign(publish_to_blog=True)
        with mock.patch("newsletter.email_utils.publish_campaign_to_blog", side_effect=RuntimeError("boom")):
            self.assertEqual(deliver_campaign(campaign), (2, 0))
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_SENT)
        self.assertFalse(BlogPost.objects.exists())


# ── The admin ─────────────────────────────────────────────────────────────────

@PLAIN_STATIC
@override_settings(SITE_URL="https://example.org", ANTHROPIC_API_KEY="")
class CampaignAdminTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("admin", "office@example.org", "pw")
        self.client.force_login(self.user)
        Subscriber.objects.create(email="a@example.org", is_active=True)
        Subscriber.objects.create(email="b@example.org", is_active=True)
        Subscriber.objects.create(email="c@example.org", is_active=False)

    def draft(self, **fields):
        defaults = dict(title="Черновик", subject="Тема", html_content="<p>Привет</p>", publish_to_blog=False)
        defaults.update(fields)
        return EmailCampaign.objects.create(**defaults)

    def url(self, name, *args):
        return reverse(f"admin:newsletter_emailcampaign_{name}", args=args)

    def test_html_is_edited_as_source_one_block_per_line(self):
        model_admin = admin.site._registry[EmailCampaign]
        request = RequestFactory().get("/admin/newsletter/emailcampaign/add/")
        request.user = self.user
        widget = model_admin.get_form(request).base_fields["html_content"].widget
        rendered = widget.render("html_content", "<table><tr><td>Hi</td></tr></table>")
        self.assertIn("&lt;table&gt;\n  &lt;tr&gt;\n    &lt;td&gt;", rendered)

    def test_pages_render(self):
        campaign = self.draft()
        self.assertEqual(self.client.get(self.url("changelist")).status_code, 200)
        self.assertEqual(self.client.get(self.url("add")).status_code, 200)
        change = self.client.get(self.url("change", campaign.pk))
        self.assertContains(change, self.url("send", campaign.pk))
        self.assertContains(change, self.url("test", campaign.pk))

    def test_send_asks_first_with_the_recipient_count(self):
        campaign = self.draft()
        r = self.client.get(self.url("send", campaign.pk))
        self.assertContains(r, '<strong id="recipient-count" style="font-size:1.3em;">2</strong>', html=False)
        self.assertEqual(mail.outbox, [])

        r = self.client.post(self.url("send", campaign.pk), follow=True)
        self.assertContains(r, "Рассылка отправлена: доставлено 2, ошибок 0.")
        self.assertEqual(len(mail.outbox), 2)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_SENT)

        # Sent once: a second POST sends nothing.
        r = self.client.post(self.url("send", campaign.pk), follow=True)
        self.assertContains(r, "уже отправлена")
        self.assertEqual(len(mail.outbox), 2)

    def test_an_empty_draft_is_not_sent(self):
        campaign = self.draft(html_content="  ")
        self.client.post(self.url("send", campaign.pk))
        self.assertEqual(mail.outbox, [])

    def test_test_email_goes_to_one_address_and_records_nothing(self):
        campaign = self.draft(preheader="Анонс")
        self.assertContains(self.client.get(self.url("test", campaign.pk)), "office@example.org")
        r = self.client.post(self.url("test", campaign.pk), {"to": "priest@example.org"}, follow=True)
        self.assertContains(r, "Тестовое письмо отправлено на priest@example.org")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["priest@example.org"])
        self.assertEqual(mail.outbox[0].subject, "[ТЕСТ] Тема")
        self.assertIn('data-preheader="true"', mail.outbox[0].body)
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)
        self.assertFalse(CampaignSend.objects.exists())

    def test_previews(self):
        campaign = self.draft()
        saved = self.client.get(self.url("preview", campaign.pk))
        self.assertContains(saved, "Привет")
        self.assertContains(saved, "background:#15375f")
        self.assertEqual(saved["X-Frame-Options"], "SAMEORIGIN")
        live = self.client.post(self.url("live_preview"), {"html": "<p>Набираю текст</p>"})
        self.assertContains(live, "Набираю текст")
        self.assertNotContains(live, "{{unsubscribe_url}}")
        self.assertEqual(self.client.get(self.url("live_preview")).status_code, 405)

    def test_publish_to_blog_by_hand(self):
        draft = self.draft()
        self.client.post(self.url("publish_blog", draft.pk))
        self.assertFalse(BlogPost.objects.exists())  # drafts never reach the blog
        sent = self.draft(subject="Отправленная", status=EmailCampaign.STATUS_SENT)
        self.client.post(self.url("publish_blog", sent.pk))
        self.client.post(self.url("publish_blog", sent.pk))
        self.assertEqual(BlogPost.objects.filter(campaign=sent).count(), 1)

    def test_resume_a_send_cut_off_midway(self):
        stuck = self.draft(status=EmailCampaign.STATUS_SENDING)
        done = self.draft(status=EmailCampaign.STATUS_SENT)
        self.client.post(self.url("changelist"), {
            "action": "resume_stuck_send", "_selected_action": [stuck.pk, done.pk]})
        stuck.refresh_from_db()
        done.refresh_from_db()
        self.assertEqual(stuck.status, EmailCampaign.STATUS_DRAFT)
        self.assertEqual(done.status, EmailCampaign.STATUS_SENT)

    def test_ai_drafting_off_without_a_key(self):
        self.assertContains(self.client.get(self.url("generate")), "ANTHROPIC_API_KEY")
        r = self.client.post(self.url("generate"), {"prompt": "Объявление о молебне"}, follow=True)
        self.assertContains(r, "ИИ не подключён")
        self.assertFalse(EmailCampaign.objects.exists())

    @override_settings(ANTHROPIC_API_KEY="test-key")
    def test_ai_drafting_creates_a_draft_for_review(self):
        with mock.patch("newsletter.admin.generate_campaign", return_value={
                    "title": "Молебен", "subject": "Молебен в субботу", "preheader": "В 10:00",
                    "html_content": "<h2>Молебен</h2><p>В субботу в 10:00.</p>"}):
            r = self.client.post(self.url("generate"), {"prompt": "Молебен в субботу в 10"})
        campaign = EmailCampaign.objects.get()
        self.assertRedirects(r, self.url("change", campaign.pk), fetch_redirect_response=False)
        self.assertEqual(campaign.status, EmailCampaign.STATUS_DRAFT)
        self.assertEqual(campaign.subject, "Молебен в субботу")
        self.assertIn("<h2>\n  Молебен\n</h2>\n<p>", campaign.html_content)  # laid out one block per line
        self.assertEqual(mail.outbox, [])


# ── AI drafting ───────────────────────────────────────────────────────────────

def fake_response(text='{"title": "T", "subject": "S", "preheader": "P", "html_content": "<p>H</p>"}',
                  stop_reason="end_turn"):
    block = mock.Mock(type="text", text=text)
    return mock.Mock(stop_reason=stop_reason, content=[mock.Mock(type="thinking"), block])


@override_settings(ANTHROPIC_API_KEY="test-key", ANTHROPIC_MODEL="", SITE_URL="https://example.org")
class GenerateCampaignTests(TestCase):
    def setUp(self):
        site = SiteSettings.get_solo()
        site.parish_name = "Тестовый приход"
        site.save()

    def generate(self, response, prompt="Объявление о молебне"):
        with mock.patch("anthropic.Anthropic") as client_cls:
            client_cls.return_value.beta.messages.create.return_value = response
            result = generate_campaign(prompt)
        return result, client_cls.return_value.beta.messages.create.call_args.kwargs

    def test_returns_the_fields_and_asks_for_structured_output(self):
        result, kwargs = self.generate(fake_response())
        self.assertEqual(result, {"title": "T", "subject": "S", "preheader": "P", "html_content": "<p>H</p>"})
        self.assertEqual(kwargs["model"], "claude-sonnet-5-5")
        self.assertEqual(kwargs["thinking"], {"type": "adaptive"})
        self.assertEqual(kwargs["output_config"]["format"]["type"], "json_schema")
        self.assertIn("Тестовый приход", kwargs["system"][0]["text"])
        self.assertEqual(kwargs["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(kwargs["messages"], [{"role": "user", "content": "Объявление о молебне"}])

    @override_settings(ANTHROPIC_MODEL="claude-opus-5-5")
    def test_model_comes_from_settings(self):
        _, kwargs = self.generate(fake_response())
        self.assertEqual(kwargs["model"], "claude-opus-5-5")

    def test_failures_are_reported_in_russian(self):
        for response, words in ((fake_response(stop_reason="refusal"), "отказался"),
                                (fake_response(stop_reason="max_tokens"), "слишком длинным"),
                                (fake_response(text="not json"), "неожиданном формате")):
            with self.subTest(words=words), self.assertRaisesMessage(CampaignAIError, words):
                self.generate(response)

    def test_needs_a_prompt_and_a_key(self):
        with self.assertRaises(CampaignAIError):
            generate_campaign("  ")
        with override_settings(ANTHROPIC_API_KEY=""), mock.patch("anthropic.Anthropic") as client_cls:
            with self.assertRaisesMessage(CampaignAIError, "ANTHROPIC_API_KEY"):
                generate_campaign("Текст")
            client_cls.assert_not_called()


# ── html_format ───────────────────────────────────────────────────────────────

class HtmlFormatTests(SimpleTestCase):
    def test_blocks_on_their_own_lines_inline_untouched(self):
        from .html_format import format_html
        html = ('<html><body><table><tr><td style="a:b">'
                '<a href="/x">Read <strong>more</strong></a> now</td></tr></table>'
                '<style>a>b{c:d}</style><pre> keep\n  me</pre></body></html>')
        out = format_html(html)
        self.assertIn('\n        <td style="a:b">\n          '
                      '<a href="/x">Read <strong>more</strong></a> now\n'
                      '        </td>\n', out)
        self.assertIn("<style>a>b{c:d}</style>", out)
        self.assertIn("<pre> keep\n  me</pre>", out)

    def test_formatting_is_stable(self):
        from .html_format import format_html
        once = format_html("<div><p>One <em>two</em></p><ul><li>x</li></ul></div>")
        self.assertEqual(format_html(once), once)

    def test_text_without_tags_is_left_alone(self):
        from .html_format import format_html
        self.assertEqual(format_html("just words"), "just words")
        self.assertEqual(format_html(""), "")
