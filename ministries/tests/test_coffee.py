"""Coffee Hour: volunteers, the rota, cycles, fasting notes, handouts, the
public pages, the reminder command and the token API."""

import hashlib
import json
from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from ministries import coffee_hour as coffee
from ministries.models import (
    CoffeeHourAssignment, CoffeeHourParticipant, FastingWeekNote, MinistryScheduleEntry,
)

from .base import MinistryTestCase, add_leader, add_member, make_ministry, make_user, next_sunday

TOKEN = "test-token-not-a-secret"
TOKEN_SHA = hashlib.sha256(TOKEN.encode()).hexdigest()


class CoffeeBase(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Трапеза после Литургии", tracks_coffee_hour=True, coffee_team_size=2)
        self.leader = make_user("leader", first_name="Старшая")
        add_leader(self.ministry, self.leader)
        self.people = [
            CoffeeHourParticipant.objects.create(
                ministry=self.ministry, full_name=f"Доброволец {n}", phone=f"000-000-000{n}",
                email=f"v{n}@example.org", order=n)
            for n in range(1, 5)
        ]
        self.sunday = next_sunday()


class RotaTests(CoffeeBase):
    def test_assign_and_unassign_through_the_page(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:coffee_assign", args=[self.ministry.slug]),
                         {"date": self.sunday.isoformat(), "participant": self.people[0].pk})
        entry = MinistryScheduleEntry.objects.get(ministry=self.ministry, date=self.sunday)
        self.assertEqual(list(entry.coffee_assignments.values_list("participant", flat=True)), [self.people[0].pk])
        self.assertIn("Доброволец 1", entry.person_name)
        self.client.post(reverse("ministries:coffee_unassign", args=[self.ministry.slug]),
                         {"date": self.sunday.isoformat(), "participant": self.people[0].pk})
        self.assertFalse(CoffeeHourAssignment.objects.filter(entry__date=self.sunday).exists())

    def test_drag_and_drop_gets_json(self):
        self.client.force_login(self.leader)
        response = self.client.post(
            reverse("ministries:coffee_assign", args=[self.ministry.slug]),
            {"date": self.sunday.isoformat(), "participant": self.people[1].pk},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertTrue(response.json()["ok"])

    def test_a_member_cannot_change_the_rota(self):
        member = make_user("member")
        add_member(self.ministry, member)
        self.client.force_login(member)
        self.client.post(reverse("ministries:coffee_assign", args=[self.ministry.slug]),
                         {"date": self.sunday.isoformat(), "participant": self.people[0].pk})
        self.assertFalse(CoffeeHourAssignment.objects.exists())

    def test_generating_fills_gaps_and_leaves_hand_made_weeks_alone(self):
        coffee.assign(self.ministry, self.sunday, self.people[3])
        created = coffee.generate_schedule(self.ministry, weeks=3)
        self.assertEqual(len(created), 2)
        first = MinistryScheduleEntry.objects.get(ministry=self.ministry, date=self.sunday)
        self.assertEqual(list(first.coffee_assignments.values_list("participant", flat=True)), [self.people[3].pk])
        for entry in created:
            self.assertEqual(entry.coffee_assignments.count(), 2)

    def test_one_turn_per_cycle_stops_when_everyone_has_served(self):
        self.ministry.one_turn_per_cycle = True
        self.ministry.save()
        created = coffee.generate_schedule(self.ministry, weeks=6)
        self.assertEqual(len(created), 2)  # four people, two a Sunday
        self.assertTrue(coffee.cycle_progress(self.ministry)["complete"])
        self.assertEqual(coffee.generate_schedule(self.ministry, weeks=6), [])

    def test_a_new_cycle_frees_everybody_after_what_is_already_planned(self):
        self.ministry.one_turn_per_cycle = True
        self.ministry.save()
        coffee.generate_schedule(self.ministry, weeks=6)
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:coffee_new_cycle", args=[self.ministry.slug]), {"fill": "4"})
        self.ministry.refresh_from_db()
        self.assertGreater(self.ministry.cycle_started_on, self.sunday)
        self.assertEqual(MinistryScheduleEntry.objects.filter(ministry=self.ministry).count(), 4)

    def test_the_served_toggle_counts_a_turn_off_the_rota(self):
        self.ministry.one_turn_per_cycle = True
        self.ministry.save()
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:coffee_volunteer_served", args=[self.ministry.slug, self.people[0].pk]))
        self.assertIn(self.people[0].pk, coffee.cycle_progress(self.ministry)["served"])
        self.client.post(reverse("ministries:coffee_volunteer_served", args=[self.ministry.slug, self.people[0].pk]),
                         {"served": "no"})
        self.assertNotIn(self.people[0].pk, coffee.cycle_progress(self.ministry)["served"])

    def test_possible_duplicates_are_flagged(self):
        CoffeeHourParticipant.objects.create(ministry=self.ministry, full_name="доброволец 1", email="other@example.org")
        flagged = [p for p in coffee.flag_duplicates(coffee.volunteers(self.ministry)) if p.possible_duplicate]
        self.assertGreaterEqual(len(flagged), 2)

    def test_volunteers_are_added_edited_and_removed(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:coffee_volunteer_add", args=[self.ministry.slug]), {
            "full_name": "Новый Доброволец", "phone": "", "email": "", "user": "", "pairing_note": "",
            "is_active": "on", "order": "9"})
        added = CoffeeHourParticipant.objects.get(full_name="Новый Доброволец")
        self.client.post(reverse("ministries:coffee_volunteer_edit", args=[self.ministry.slug, added.pk]), {
            "full_name": "Новый Доброволец", "phone": "000", "email": "", "user": "", "pairing_note": "с сестрой",
            "order": "9"})
        added.refresh_from_db()
        self.assertEqual(added.pairing_note, "с сестрой")
        self.assertFalse(added.is_active)
        self.client.post(reverse("ministries:coffee_volunteer_delete", args=[self.ministry.slug, added.pk]))
        self.assertFalse(CoffeeHourParticipant.objects.filter(pk=added.pk).exists())

    def test_settings_change_the_team_size(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:coffee_settings", args=[self.ministry.slug]),
                         {"team_size": "3", "one_turn_per_cycle": "on", "cycle_started_on": ""})
        self.ministry.refresh_from_db()
        self.assertEqual(self.ministry.coffee_team_size, 3)
        self.assertTrue(self.ministry.one_turn_per_cycle)

    def test_the_ministry_page_shows_the_rota(self):
        coffee.generate_schedule(self.ministry, weeks=2)
        self.client.force_login(self.leader)
        response = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertContains(response, "data-coffee-calendar")
        self.assertContains(response, "Доброволец 1")
        self.assertContains(response, "/static/js/ministries-rota.js")


class FastingNoteTests(CoffeeBase):
    def test_a_leader_writes_and_resets_a_note(self):
        self.client.force_login(self.leader)
        url = reverse("ministries:coffee_fasting_note", args=[self.ministry.slug])
        self.client.post(url, {"date": self.sunday.isoformat(), "is_fast": "on", "label_ru": "Особый день",
                               "note_ru": "Только постное", "label_en": "", "note_en": ""})
        note = FastingWeekNote.objects.get(date=self.sunday)
        self.assertEqual(note.label_ru, "Особый день")
        from ministries.fasting import sunday_guidance

        self.assertEqual(sunday_guidance(self.sunday)["label_ru"], "Особый день")
        self.client.post(url, {"date": self.sunday.isoformat(), "reset": "1"})
        self.assertFalse(FastingWeekNote.objects.filter(date=self.sunday).exists())


class HandoutAndPublicPagesTests(CoffeeBase):
    def setUp(self):
        super().setUp()
        coffee.generate_schedule(self.ministry, weeks=4)

    def test_the_handout_lists_the_team_and_the_duties(self):
        self.client.force_login(self.leader)
        response = self.client.get(reverse("ministries:coffee_handout", args=[self.ministry.slug]),
                                   {"date": self.sunday.isoformat()})
        self.assertContains(response, "Доброволец")
        self.assertContains(response, "Coffee Hour")

    def test_the_public_schedule_shows_names_but_no_phones(self):
        response = self.client.get(reverse("ministries:coffee_hour_schedule"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Доброволец 1")
        self.assertNotContains(response, "000-000-0001")

    def test_the_print_sheet_hides_phones_from_guests(self):
        response = self.client.get(reverse("ministries:coffee_hour_schedule_print"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "000-000-0001")
        self.assertContains(response, "noindex")

    def test_the_print_sheet_shows_phones_to_the_leader_unless_asked_not_to(self):
        self.client.force_login(self.leader)
        url = reverse("ministries:coffee_hour_schedule_print")
        self.assertContains(self.client.get(url), "000-000-0001")
        self.assertNotContains(self.client.get(url, {"phones": "0"}), "000-000-0001")

    def test_the_pdf(self):
        response = self.client.get(reverse("ministries:coffee_hour_schedule_pdf"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_a_closed_ministry_keeps_its_rota_off_the_public_page(self):
        self.ministry.is_private = True
        self.ministry.save()
        response = self.client.get(reverse("ministries:coffee_hour_schedule"))
        self.assertNotContains(response, "Доброволец 1")


class ReminderCommandTests(CoffeeBase):
    def setUp(self):
        super().setUp()
        self.soon = timezone.localdate() + timedelta(days=2)
        entry = coffee.entry_for_date(self.ministry, self.soon, create=True)
        for slot, person in enumerate(self.people[:2]):
            CoffeeHourAssignment.objects.create(entry=entry, participant=person, order=slot)
        self.entry = entry

    def test_one_letter_to_the_whole_team_and_never_twice(self):
        call_command("send_coffee_hour_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sorted(mail.outbox[0].to), ["v1@example.org", "v2@example.org"])
        self.assertIn("https://example.org/", mail.outbox[0].body)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.reminders_sent, [3])
        call_command("send_coffee_hour_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    def test_dry_run_sends_nothing(self):
        out = StringIO()
        call_command("send_coffee_hour_reminders", "--dry-run", stdout=out)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn("пробный", out.getvalue())
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.reminders_sent, [])

    def test_other_ministries_are_not_reminded(self):
        choir = make_ministry("Хор")
        MinistryScheduleEntry.objects.create(ministry=choir, date=self.soon, person=self.leader)
        call_command("send_coffee_hour_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)

    def test_the_leader_can_remind_by_hand(self):
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:schedule_remind", args=[self.entry.pk]))
        self.assertEqual(len(mail.outbox), 1)

    def test_the_site_scheduler_runs_it_daily(self):
        from core.scheduler import JOBS

        job = next(j for j in JOBS if j.command == ("send_coffee_hour_reminders",))
        self.assertEqual(job.cron.split()[2:], ["*", "*", "*"])


@override_settings(COFFEE_HOUR_API_TOKEN_SHA256=TOKEN_SHA)
class CoffeeApiTests(CoffeeBase):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}

    def _post(self, path, data, **headers):
        return self.client.post(f"/api/ministries/coffee-hour/{path}", json.dumps(data),
                                content_type="application/json", **headers)

    def test_no_token_no_answer(self):
        self.assertEqual(self.client.get("/api/ministries/coffee-hour/").status_code, 401)
        bad = {"HTTP_AUTHORIZATION": "Bearer wrong"}
        self.assertEqual(self.client.get("/api/ministries/coffee-hour/", **bad).status_code, 401)

    @override_settings(COFFEE_HOUR_API_TOKEN_SHA256="")
    def test_a_blank_setting_switches_the_api_off(self):
        self.assertEqual(self.client.get("/api/ministries/coffee-hour/", **self.auth).status_code, 401)

    def test_the_state(self):
        response = self.client.get("/api/ministries/coffee-hour/", **self.auth)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["ministry"]["slug"], self.ministry.slug)
        self.assertEqual(len(data["volunteers"]), 4)

    def test_assign_dry_run_writes_nothing(self):
        response = self._post("assign/", {"date": self.sunday.isoformat(),
                                          "participant_ids": [self.people[0].pk], "dry_run": True}, **self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["added_ids"], [self.people[0].pk])
        self.assertFalse(CoffeeHourAssignment.objects.exists())

    def test_assign_then_unassign(self):
        self._post("assign/", {"date": self.sunday.isoformat(), "participant_ids": [self.people[0].pk]}, **self.auth)
        self.assertTrue(CoffeeHourAssignment.objects.filter(participant=self.people[0]).exists())
        self._post("unassign/", {"date": self.sunday.isoformat(), "participant_ids": [self.people[0].pk]}, **self.auth)
        self.assertFalse(CoffeeHourAssignment.objects.exists())

    def test_a_weekday_is_refused(self):
        monday = self.sunday + timedelta(days=1)
        response = self._post("assign/", {"date": monday.isoformat(), "participant_ids": [self.people[0].pk]},
                              **self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a Sunday", response.json()["error"])

    def test_someone_from_another_ministry_is_refused(self):
        other = make_ministry("Кофе-брейк", tracks_coffee_hour=True)
        stranger = CoffeeHourParticipant.objects.create(ministry=other, full_name="Чужой")
        response = self._post("assign/", {"ministry": self.ministry.slug, "date": self.sunday.isoformat(),
                                          "participant_ids": [stranger.pk]}, **self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(CoffeeHourAssignment.objects.exists())

    def test_moving_the_cycle(self):
        response = self._post("cycle/", {"started_on": self.sunday.isoformat()}, **self.auth)
        self.assertEqual(response.status_code, 200)
        self.ministry.refresh_from_db()
        self.assertEqual(self.ministry.cycle_started_on, self.sunday)

    def test_wrong_method(self):
        self.assertEqual(self.client.get("/api/ministries/coffee-hour/assign/", **self.auth).status_code, 405)
