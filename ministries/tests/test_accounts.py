"""Sign-up, approval, sign-in, profile, notifications, password reset, dashboard."""

from django.contrib.auth.models import User
from django.core import mail
from django.test import override_settings
from django.urls import reverse

from council.models import ActionItem
from ministries.models import AccountSignup, NotificationSetting, PortalProfile

from .base import (
    MinistryTestCase, add_leader, add_member, form_timestamp, make_council_member, make_ministry, make_user,
)


def signup_data(**overrides):
    data = {
        "first_name": "Анна", "last_name": "Тестова", "email": "anna@example.org",
        "username": "anna", "password1": "Very-long-pass-123", "password2": "Very-long-pass-123",
        "website": "", "ts": form_timestamp(),
    }
    data.update(overrides)
    return data


@override_settings(OFFICE_EMAIL="office@example.org")
class SignupTests(MinistryTestCase):
    def test_signup_creates_an_inactive_account_waiting_for_approval(self):
        response = self.client.post(reverse("ministries:signup"), signup_data())
        self.assertRedirects(response, reverse("ministries:account_pending"))
        user = User.objects.get(username="anna")
        self.assertFalse(user.is_active)
        self.assertEqual(user.email, "anna@example.org")
        self.assertFalse(user.account_signup.approved)
        self.assertEqual(len(mail.outbox), 1)  # the office is told
        self.assertEqual(mail.outbox[0].to, ["office@example.org"])
        self.assertIn("ждёт одобрения", mail.outbox[0].subject)

    def test_the_honeypot_stops_a_robot(self):
        response = self.client.post(reverse("ministries:signup"), signup_data(website="http://spam.example"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="anna").exists())

    def test_a_form_sent_in_a_second_is_refused(self):
        response = self.client.post(reverse("ministries:signup"), signup_data(ts=form_timestamp(0)))
        self.assertContains(response, "слишком быстро")
        self.assertFalse(User.objects.filter(username="anna").exists())

    def test_a_forged_timestamp_is_refused(self):
        response = self.client.post(reverse("ministries:signup"), signup_data(ts="forged"))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(username="anna").exists())

    def test_an_e_mail_already_in_use_is_refused(self):
        make_user("other", email="anna@example.org")
        response = self.client.post(reverse("ministries:signup"), signup_data())
        self.assertContains(response, "уже есть")

    def test_the_signup_page_hides_the_honeypot(self):
        response = self.client.get(reverse("ministries:signup"))
        self.assertContains(response, 'class="mhp" aria-hidden="true"')


class ApprovalTests(MinistryTestCase):
    def setUp(self):
        self.applicant = make_user("newcomer", active=False, first_name="Пётр")
        self.signup = AccountSignup.objects.create(user=self.applicant)

    def test_a_pending_account_is_told_why_it_cannot_sign_in(self):
        response = self.client.post(reverse("ministries:login"),
                                    {"username": "newcomer", "password": "pw-Strong-12345"})
        self.assertContains(response, "ещё ждёт одобрения")

    def test_a_wrong_password_reveals_nothing(self):
        response = self.client.post(reverse("ministries:login"),
                                    {"username": "newcomer", "password": "wrong"})
        self.assertNotContains(response, "ещё ждёт одобрения")

    def test_a_ministry_leader_may_approve_and_the_person_is_written_to(self):
        leader = make_user("leader")
        add_leader(make_ministry(), leader)
        self.client.force_login(leader)
        self.assertEqual(self.client.get(reverse("ministries:account_approvals")).status_code, 200)
        self.client.post(reverse("ministries:account_approve", args=[self.signup.pk]))
        self.applicant.refresh_from_db()
        self.signup.refresh_from_db()
        self.assertTrue(self.applicant.is_active)
        self.assertTrue(self.signup.approved)
        self.assertEqual(self.signup.approved_by, leader)
        self.assertEqual(mail.outbox[-1].to, ["newcomer@example.org"])
        self.assertIn("одобрена", mail.outbox[-1].subject)

    def test_a_council_member_may_approve(self):
        self.client.force_login(make_council_member())
        self.client.post(reverse("ministries:account_approve", args=[self.signup.pk]))
        self.applicant.refresh_from_db()
        self.assertTrue(self.applicant.is_active)

    def test_a_plain_member_may_not_approve(self):
        member = make_user("member")
        add_member(make_ministry(), member)
        self.client.force_login(member)
        response = self.client.post(reverse("ministries:account_approve", args=[self.signup.pk]))
        self.assertRedirects(response, reverse("ministries:dashboard"))
        self.applicant.refresh_from_db()
        self.assertFalse(self.applicant.is_active)

    def test_declining_removes_the_account(self):
        self.client.force_login(make_user("boss", is_staff=True))
        self.client.post(reverse("ministries:account_decline", args=[self.signup.pk]))
        self.assertFalse(User.objects.filter(username="newcomer").exists())

    def test_an_approved_account_cannot_be_declined(self):
        self.signup.approved = True
        self.signup.save()
        self.client.force_login(make_user("boss", is_staff=True))
        self.client.post(reverse("ministries:account_decline", args=[self.signup.pk]))
        self.assertTrue(User.objects.filter(username="newcomer").exists())


class SignInTests(MinistryTestCase):
    def test_signing_in_lands_on_the_dashboard(self):
        make_user("reader")
        response = self.client.post(reverse("ministries:login"),
                                    {"username": "reader", "password": "pw-Strong-12345"})
        self.assertRedirects(response, reverse("ministries:dashboard"), fetch_redirect_response=False)

    def test_the_portal_needs_a_sign_in(self):
        response = self.client.get(reverse("ministries:dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("ministries:login"), response["Location"])


class ProfileTests(MinistryTestCase):
    def setUp(self):
        self.user = make_user("reader")
        self.client.force_login(self.user)

    def test_profile_saves_name_and_phone(self):
        response = self.client.post(reverse("ministries:profile"), {
            "first_name": "Мария", "last_name": "Тестова", "email": "reader@example.org",
            "phone": "000-000-0000", "parish_connection": "пою в хоре"})
        self.assertRedirects(response, reverse("ministries:profile"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Мария")
        self.assertEqual(PortalProfile.objects.get(user=self.user).phone, "000-000-0000")

    def test_notification_level_is_saved(self):
        self.client.post(reverse("ministries:notification_settings"), {"ministry_level": "off"})
        self.assertEqual(NotificationSetting.objects.get(user=self.user).ministry_level, "off")

    def test_password_change_page_is_russian(self):
        response = self.client.get(reverse("ministries:password_change"))
        self.assertContains(response, "Пароль")


class PasswordResetTests(MinistryTestCase):
    def test_the_reset_letter_points_at_the_public_address(self):
        make_user("reader")
        response = self.client.post(reverse("ministries:password_reset"), {"email": "reader@example.org"})
        self.assertRedirects(response, reverse("ministries:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Восстановление пароля", mail.outbox[0].subject)
        self.assertIn("https://example.org/", mail.outbox[0].body)

    def test_an_unknown_address_sends_nothing_but_says_the_same(self):
        response = self.client.post(reverse("ministries:password_reset"), {"email": "nobody@example.org"})
        self.assertRedirects(response, reverse("ministries:password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)


class DashboardTests(MinistryTestCase):
    def test_my_tasks_and_ministries_are_listed(self):
        user = make_user("reader", first_name="Ольга")
        ministry = make_ministry("Сестричество")
        add_member(ministry, user)
        ActionItem.objects.create(title="Купить свечи", assignee=user, ministry=ministry)
        self.client.force_login(user)
        response = self.client.get(reverse("ministries:dashboard"))
        self.assertContains(response, "Здравствуйте, Ольга")
        self.assertContains(response, "Купить свечи")
        self.assertContains(response, "Сестричество")

    def test_an_approver_sees_waiting_sign_ups(self):
        AccountSignup.objects.create(user=make_user("waiting", active=False))
        self.client.force_login(make_council_member())
        response = self.client.get(reverse("ministries:dashboard"))
        self.assertContains(response, reverse("ministries:account_approvals"))

    def test_a_task_can_be_ticked_off_from_the_dashboard(self):
        leader = make_user("leader")
        ministry = make_ministry()
        add_leader(ministry, leader)
        task = ActionItem.objects.create(title="Позвонить", assignee=leader, ministry=ministry)
        self.client.force_login(leader)
        response = self.client.post(reverse("ministries:task_toggle", args=[task.pk]), {"next": "dashboard"})
        self.assertRedirects(response, reverse("ministries:dashboard"), fetch_redirect_response=False)
        task.refresh_from_db()
        self.assertEqual(task.status, ActionItem.Status.DONE)
