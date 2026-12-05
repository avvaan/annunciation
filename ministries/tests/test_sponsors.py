"""Sponsors: the list, CSV import with column repair, export, totals, the contact log."""

import csv
import io
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from ministries.care_views import SPONSOR_IMPORT_SESSION_KEY, sponsor_totals
from ministries.models import Sponsor, SponsorContact
from ministries.sponsor_import import parse_sponsor_csv, preview_sponsor_import

from .base import MinistryTestCase, add_leader, add_member, make_ministry, make_user

# A hand-kept list with the usual damage: a section heading on a line of its
# own, an e-mail typed under "Телефон", a website under "Примечание", the same
# sponsor twice and an empty line.
MESSY_CSV = (
    "№,Название,Адрес,Телефон,Email,Примечание,Сколько просим\n"
    "Рестораны,,,,,,\n"
    "1,Пекарня «Колос»,100 Main St,info@bakery.example,,bakery.example,\"$1,500.00\"\n"
    "2,Типография Слово,000-000-0000,,print@example.org,помогали в прошлом году,\n"
    "3,Пекарня «Колос»,,,,,\n"
    "4,,,,,,\n"
)


def csv_upload(text, name="sponsors.csv"):
    return SimpleUploadedFile(name, text.encode("utf-8"), content_type="text/csv")


class ImportParsingTests(MinistryTestCase):
    def test_misplaced_values_find_their_columns(self):
        parsed = parse_sponsor_csv(MESSY_CSV.encode("utf-8"))
        bakery, printer, repeat = parsed["rows"]
        self.assertEqual(bakery["email"], "info@bakery.example")
        self.assertEqual(bakery["phone"], "")
        self.assertEqual(bakery["website"], "https://bakery.example")
        self.assertEqual(bakery["address"], "100 Main St")
        self.assertEqual(bakery["amount_requested"], "1500.0")
        self.assertEqual(bakery["group"], "")  # a row number is not a group
        self.assertEqual(printer["email"], "print@example.org")
        self.assertEqual(printer["notes"], "помогали в прошлом году")
        self.assertEqual(repeat["line"], 5)
        self.assertEqual([line for line, _why in parsed["skipped"]], [2, 6])

    def test_a_file_without_a_name_column_is_refused(self):
        from ministries.sponsor_import import SponsorImportError

        with self.assertRaises(SponsorImportError):
            parse_sponsor_csv("Телефон,Адрес\n000,ул.\n".encode("utf-8"))

    def test_repeats_and_known_sponsors_are_told_apart(self):
        ministry = make_ministry("Праздники", tracks_sponsors=True)
        Sponsor.objects.create(ministry=ministry, name="Типография слово")
        preview = preview_sponsor_import(ministry, parse_sponsor_csv(MESSY_CSV.encode("utf-8"))["rows"])
        self.assertEqual([r["name"] for r in preview["new"]], ["Пекарня «Колос»"])
        self.assertEqual(len(preview["already"]), 1)
        self.assertEqual(len(preview["repeats"]), 1)

    def test_a_windows_1251_file_is_read(self):
        parsed = parse_sponsor_csv("Название,Телефон\nМагазин,000\n".encode("cp1251"))
        self.assertEqual(parsed["rows"][0]["name"], "Магазин")


class SponsorPageTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Праздники и ярмарки", tracks_sponsors=True)
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member")
        add_member(self.ministry, self.member)

    def test_preview_then_confirm(self):
        self.client.force_login(self.leader)
        url = reverse("ministries:sponsors_import", args=[self.ministry.slug])
        response = self.client.post(url, {"csv_file": csv_upload(MESSY_CSV)})
        self.assertContains(response, "Пекарня «Колос»")
        self.assertFalse(Sponsor.objects.exists())  # nothing before confirming
        self.assertIn(SPONSOR_IMPORT_SESSION_KEY, self.client.session)
        response = self.client.post(url, {"confirm": "1"})
        self.assertRedirects(response, reverse("ministries:sponsors", args=[self.ministry.slug]))
        self.assertEqual(Sponsor.objects.filter(ministry=self.ministry).count(), 2)
        bakery = Sponsor.objects.get(name="Пекарня «Колос»")
        self.assertEqual(bakery.amount_requested, Decimal("1500.00"))
        self.assertNotIn(SPONSOR_IMPORT_SESSION_KEY, self.client.session)

    def test_a_member_cannot_import(self):
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:sponsors_import", args=[self.ministry.slug]),
                         {"csv_file": csv_upload(MESSY_CSV)})
        self.client.post(reverse("ministries:sponsors_import", args=[self.ministry.slug]), {"confirm": "1"})
        self.assertFalse(Sponsor.objects.exists())

    def test_adding_and_listing(self):
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:sponsors", args=[self.ministry.slug]), {
            "name": "Аптека", "category": "business", "level": "undecided", "status": "to_contact"})
        sponsor = Sponsor.objects.get(name="Аптека")
        self.assertEqual(sponsor.added_by, self.member)
        response = self.client.get(reverse("ministries:sponsors", args=[self.ministry.slug]), {"q": "апт"})
        self.assertContains(response, "Аптека")

    def test_logging_a_call_moves_the_status(self):
        sponsor = Sponsor.objects.create(ministry=self.ministry, name="Аптека")
        self.client.force_login(self.member)
        prefix = f"c{sponsor.pk}"
        self.client.post(reverse("ministries:sponsor_contact_add", args=[sponsor.pk]), {
            f"{prefix}-contacted_by": self.member.pk, f"{prefix}-contacted_on": "2026-11-20",
            f"{prefix}-method": "phone", f"{prefix}-outcome": "Обещали подумать",
            f"{prefix}-next_step": "Позвонить через неделю", f"{prefix}-new_status": "in_talks",
            f"{prefix}-new_follow_up_on": "2026-11-27"})
        sponsor.refresh_from_db()
        self.assertEqual(sponsor.status, Sponsor.STATUS_IN_TALKS)
        self.assertEqual(str(sponsor.follow_up_on), "2026-11-27")
        self.assertEqual(SponsorContact.objects.get(sponsor=sponsor).outcome, "Обещали подумать")

    def test_a_call_without_an_outcome_is_not_logged(self):
        sponsor = Sponsor.objects.create(ministry=self.ministry, name="Аптека")
        self.client.force_login(self.member)
        prefix = f"c{sponsor.pk}"
        self.client.post(reverse("ministries:sponsor_contact_add", args=[sponsor.pk]), {
            f"{prefix}-contacted_on": "2026-11-20", f"{prefix}-method": "phone", f"{prefix}-outcome": " "})
        self.assertFalse(SponsorContact.objects.exists())

    def test_the_csv_export(self):
        Sponsor.objects.create(ministry=self.ministry, name="Аптека", amount_committed=Decimal("250"))
        self.client.force_login(self.leader)
        response = self.client.get(reverse("ministries:sponsors_csv", args=[self.ministry.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"{self.ministry.pk}-sponsors.csv", response["Content-Disposition"])
        text = response.content.decode("utf-8")
        self.assertTrue(text.startswith("﻿"))
        rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
        self.assertEqual(rows[0][0], "Спонсор")
        self.assertEqual(rows[1][0], "Аптека")

    def test_members_do_not_download_the_list(self):
        self.client.force_login(self.member)
        response = self.client.get(reverse("ministries:sponsors_csv", args=[self.ministry.slug]))
        self.assertEqual(response.status_code, 302)

    def test_totals_leave_out_the_archive(self):
        sponsors = [
            Sponsor(ministry=self.ministry, name="А", amount_requested=Decimal("100"), amount_received=Decimal("50")),
            Sponsor(ministry=self.ministry, name="Б", amount_committed=Decimal("30")),
            Sponsor(ministry=self.ministry, name="В", amount_requested=Decimal("999"), status=Sponsor.STATUS_ARCHIVED),
        ]
        totals = sponsor_totals(sponsors)
        self.assertEqual(totals, {"requested": Decimal("100"), "committed": Decimal("30"), "received": Decimal("50")})

    def test_who_may_edit(self):
        mine = Sponsor.objects.create(ministry=self.ministry, name="Моё", added_by=self.member)
        theirs = Sponsor.objects.create(ministry=self.ministry, name="Чужое", added_by=self.leader)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:sponsor_edit", args=[mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("ministries:sponsor_edit", args=[theirs.pk])).status_code, 302)
        self.client.post(reverse("ministries:sponsor_delete", args=[theirs.pk]))
        self.assertTrue(Sponsor.objects.filter(pk=theirs.pk).exists())

    def test_outsiders_see_nothing(self):
        self.client.force_login(make_user("stranger"))
        response = self.client.get(reverse("ministries:sponsors", args=[self.ministry.slug]))
        self.assertEqual(response.status_code, 302)
