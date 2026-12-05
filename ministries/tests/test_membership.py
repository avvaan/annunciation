"""Joining, approving, adding, promoting, removing; the members page; editing."""

from django.conf import settings
from django.core import mail
from django.urls import reverse
from django.utils import translation

from ministries.models import Ministry, MinistryMembership

from .base import MinistryTestCase, add_leader, add_member, make_ministry, make_user


class MembershipTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Хор")
        self.leader = make_user("leader", first_name="Регент")
        add_leader(self.ministry, self.leader)
        self.person = make_user("person", first_name="Ирина")

    def test_joining_makes_a_pending_request_and_tells_the_leader(self):
        self.client.force_login(self.person)
        self.client.post(reverse("ministries:ministry_join", args=[self.ministry.slug]), {"message": "Пою альтом"})
        membership = MinistryMembership.objects.get(ministry=self.ministry, user=self.person)
        self.assertEqual(membership.status, MinistryMembership.Status.PENDING)
        self.assertEqual(membership.message, "Пою альтом")
        self.assertFalse(self.ministry.is_member(self.person))
        self.assertIn("leader@example.org", [a for m in mail.outbox for a in m.to + m.bcc])

    def test_the_leader_approves_and_the_person_is_written_to(self):
        membership = add_member(self.ministry, self.person, status=MinistryMembership.Status.PENDING)
        self.client.force_login(self.leader)
        response = self.client.post(reverse("ministries:membership_approve", args=[membership.pk]), {"next": "members"})
        self.assertRedirects(response, reverse("ministries:ministry_members", args=[self.ministry.slug]))
        membership.refresh_from_db()
        self.assertEqual(membership.status, MinistryMembership.Status.ACTIVE)
        self.assertTrue(self.ministry.is_member(self.person))
        self.assertTrue(any("person@example.org" in m.to for m in mail.outbox))

    def test_a_member_cannot_approve(self):
        add_member(self.ministry, make_user("member"))
        pending = add_member(self.ministry, self.person, status=MinistryMembership.Status.PENDING)
        self.client.force_login(self.ministry.memberships.get(user__username="member").user)
        self.client.post(reverse("ministries:membership_approve", args=[pending.pk]))
        pending.refresh_from_db()
        self.assertEqual(pending.status, MinistryMembership.Status.PENDING)

    def test_a_leader_adds_an_account_directly_as_co_leader(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:member_add", args=[self.ministry.slug]),
                         {"user": self.person.pk, "role": "leader"})
        membership = MinistryMembership.objects.get(ministry=self.ministry, user=self.person)
        self.assertEqual(membership.role, "leader")
        self.assertTrue(self.ministry.leaders.filter(pk=self.person.pk).exists())

    def test_promote_and_demote(self):
        membership = add_member(self.ministry, self.person)
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:member_promote", args=[membership.pk]))
        self.assertTrue(self.ministry.is_leader(self.person))
        self.client.post(reverse("ministries:member_demote", args=[membership.pk]))
        self.assertFalse(Ministry.objects.get(pk=self.ministry.pk).is_leader(self.person))
        self.assertTrue(self.ministry.is_member(self.person))

    def test_remove(self):
        membership = add_member(self.ministry, self.person)
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:member_remove", args=[membership.pk]))
        self.assertFalse(self.ministry.is_member(self.person))

    def test_leaving(self):
        add_member(self.ministry, self.person)
        self.client.force_login(self.person)
        self.client.post(reverse("ministries:ministry_leave", args=[self.ministry.slug]))
        self.assertFalse(self.ministry.is_member(self.person))

    def test_the_members_page_lists_people_and_waiting_requests(self):
        add_member(self.ministry, self.person)
        add_member(self.ministry, make_user("waiting", first_name="Глеб"), status=MinistryMembership.Status.PENDING)
        self.client.force_login(self.leader)
        response = self.client.get(reverse("ministries:ministry_members", args=[self.ministry.slug]))
        self.assertContains(response, "Ирина")
        self.assertContains(response, "Глеб")
        self.assertContains(response, "Заявки на участие")

    def test_a_closed_ministry_shows_guests_the_locked_page(self):
        self.ministry.is_private = True
        self.ministry.save()
        self.client.force_login(self.person)
        response = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertTemplateUsed(response, "ministries/ministry_locked.html")
        response = self.client.get(reverse("ministries:ministry_members", args=[self.ministry.slug]))
        self.assertEqual(response.status_code, 302)


class MinistryEditTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Сестричество")
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)

    def test_the_leader_edits_the_page_in_russian_even_from_the_english_site(self):
        # A request under /en/ leaves English active in this thread; put the
        # site language back so the tests after this one reverse Russian URLs.
        self.addCleanup(translation.activate, settings.LANGUAGE_CODE)
        self.client.force_login(self.leader)
        response = self.client.post("/en" + reverse("ministries:ministry_edit", args=[self.ministry.slug]), {
            "description": "Помогаем больным.", "announcement": "", "publish_photos": "on"})
        self.assertEqual(response.status_code, 302)
        self.ministry.refresh_from_db()
        self.assertEqual(self.ministry.description_ru, "Помогаем больным.")
        self.assertFalse(self.ministry.description_en)

    def test_a_member_cannot_edit(self):
        member = make_user("member")
        add_member(self.ministry, member)
        self.client.force_login(member)
        self.client.post(reverse("ministries:ministry_edit", args=[self.ministry.slug]), {"description": "Чужое"})
        self.ministry.refresh_from_db()
        self.assertNotEqual(self.ministry.description_ru, "Чужое")
