"""Documents and reports with their visibility; discussions with attachments."""

from django.core import mail
from django.urls import reverse

from ministries.models import (
    MinistryAttachment, MinistryComment, MinistryDocument, MinistryReport, MinistryTopic, NotificationSetting,
)

from .base import MinistryTestCase, add_leader, add_member, image_upload, make_ministry, make_user, text_upload


class LibraryTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Воскресная школа")
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member")
        add_member(self.ministry, self.member)

    def _document(self, title, visibility):
        return MinistryDocument.objects.create(
            ministry=self.ministry, title=title, file=text_upload(), visibility=visibility, uploaded_by=self.leader)

    def test_the_leader_uploads_a_document_and_members_are_told(self):
        self.client.force_login(self.leader)
        response = self.client.post(reverse("ministries:document_add", args=[self.ministry.slug]), {
            "title": "Программа", "category": "general", "file": text_upload("plan.txt"),
            "description": "", "visibility": "members"})
        self.assertEqual(response.status_code, 302)
        document = MinistryDocument.objects.get(title="Программа")
        self.assertTrue(document.file.storage.exists(document.file.name))
        self.assertTrue(any("member@example.org" in m.to + m.bcc for m in mail.outbox))

    def test_visibility_tiers(self):
        everyone = self._document("Для всех", "all")
        members = self._document("Для участников", "members")
        leaders = self._document("Для руководителей", "leaders")

        # "Все посетители портала": signed in, not the anonymous public.
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[everyone.pk])).status_code, 302)
        self.client.force_login(make_user("parishioner"))
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[everyone.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[members.pk])).status_code, 404)

        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[members.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[leaders.pk])).status_code, 404)

        self.client.force_login(self.leader)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[leaders.pk])).status_code, 200)

    def test_a_missing_file_is_a_404_not_a_500(self):
        document = self._document("Потерянный", "all")
        document.file.storage.delete(document.file.name)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:document_download", args=[document.pk])).status_code, 404)

    def test_the_public_page_lists_only_open_documents_and_only_when_signed_in(self):
        self._document("Открытый файл", "all")
        self._document("Внутренний файл", "members")
        url = reverse("ministries:ministry_detail", args=[self.ministry.slug])
        self.assertNotContains(self.client.get(url), "Открытый файл")
        self.client.force_login(make_user("parishioner"))
        response = self.client.get(url)
        self.assertContains(response, "Открытый файл")
        self.assertNotContains(response, "Внутренний файл")

    def test_a_report_without_a_file_is_read_on_its_page(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:report_add", args=[self.ministry.slug]), {
            "title": "Итоги года", "period": "2026", "body": "Всё получилось.", "visibility": "members"})
        report = MinistryReport.objects.get(title="Итоги года")
        self.client.force_login(self.member)
        response = self.client.get(reverse("ministries:report_detail", args=[report.pk]))
        self.assertContains(response, "Всё получилось.")

    def test_a_leaders_only_report_is_hidden_from_members(self):
        report = MinistryReport.objects.create(ministry=self.ministry, title="Финансы", body="…", visibility="leaders")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:report_detail", args=[report.pk])).status_code, 404)

    def test_only_the_leader_deletes_a_document(self):
        document = self._document("Удаляемый", "all")
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:document_delete", args=[document.pk]))
        self.assertTrue(MinistryDocument.objects.filter(pk=document.pk).exists())
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:document_delete", args=[document.pk]))
        self.assertFalse(MinistryDocument.objects.filter(pk=document.pk).exists())


class DiscussionTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Хор")
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member")
        add_member(self.ministry, self.member)
        self.outsider = make_user("outsider")

    def test_a_topic_with_attachments(self):
        self.client.force_login(self.member)
        response = self.client.post(reverse("ministries:ministry_detail", args=[self.ministry.slug]), {
            "submit_topic": "1", "title": "Ноты к Пасхе", "body": "Прикладываю.",
            "attachments": [text_upload("score.txt"), image_upload("page.png")]})
        topic = MinistryTopic.objects.get(title="Ноты к Пасхе")
        self.assertRedirects(response, reverse("ministries:topic_detail", args=[topic.pk]))
        self.assertEqual(topic.attachments.count(), 2)
        page = self.client.get(reverse("ministries:topic_detail", args=[topic.pk]))
        self.assertContains(page, "score.txt")
        image = topic.attachments.get(file__endswith=".png")
        self.assertContains(page, f'<img src="{reverse("ministries:attachment_download", args=[image.pk])}"')

    def test_attachments_are_for_members_only(self):
        topic = MinistryTopic.objects.create(ministry=self.ministry, title="Т", author=self.member)
        attachment = MinistryAttachment.objects.create(topic=topic, file=text_upload(), uploaded_by=self.member)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(reverse("ministries:attachment_download", args=[attachment.pk])).status_code, 404)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:attachment_download", args=[attachment.pk])).status_code, 200)

    def test_a_reply_needs_text_or_a_file(self):
        topic = MinistryTopic.objects.create(ministry=self.ministry, title="Т", author=self.leader)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:topic_detail", args=[topic.pk]), {"body": ""})
        self.assertEqual(topic.comments.count(), 0)
        response = self.client.post(reverse("ministries:topic_detail", args=[topic.pk]),
                                    {"body": "", "attachments": [text_upload("only-a-file.txt")]})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].endswith("#bottom"))
        self.assertEqual(topic.comments.count(), 1)
        self.assertEqual(topic.comments.get().attachments.count(), 1)

    def test_a_reply_notifies_the_others_but_not_those_who_switched_off(self):
        quiet = make_user("quiet")
        add_member(self.ministry, quiet)
        NotificationSetting.objects.create(user=quiet, ministry_level="off")
        topic = MinistryTopic.objects.create(ministry=self.ministry, title="Т", author=self.leader)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:topic_detail", args=[topic.pk]), {"body": "Согласен"})
        addresses = {a for m in mail.outbox for a in m.to + m.bcc}
        self.assertIn("leader@example.org", addresses)
        self.assertNotIn("quiet@example.org", addresses)
        self.assertNotIn("member@example.org", addresses)

    def test_outsiders_cannot_read_a_topic(self):
        topic = MinistryTopic.objects.create(ministry=self.ministry, title="Т", author=self.leader)
        self.client.force_login(self.outsider)
        response = self.client.get(reverse("ministries:topic_detail", args=[topic.pk]))
        self.assertTemplateUsed(response, "ministries/ministry_locked.html")
        self.assertNotContains(response, "Ответить")

    def test_the_author_deletes_a_reply_and_the_leader_deletes_a_topic(self):
        topic = MinistryTopic.objects.create(ministry=self.ministry, title="Т", author=self.member)
        comment = MinistryComment.objects.create(topic=topic, author=self.member, body="ой")
        other = MinistryComment.objects.create(topic=topic, author=self.leader, body="ответ")
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:comment_delete", args=[comment.pk]))
        self.client.post(reverse("ministries:comment_delete", args=[other.pk]))
        self.assertFalse(MinistryComment.objects.filter(pk=comment.pk).exists())
        self.assertTrue(MinistryComment.objects.filter(pk=other.pk).exists())
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:topic_delete", args=[topic.pk]))
        self.assertFalse(MinistryTopic.objects.filter(pk=topic.pk).exists())
