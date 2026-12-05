"""Tasks (council ActionItems with a ministry), the ministry gallery, its
mirror in the public photo gallery, and ministry events."""

from datetime import timedelta
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone, translation

from council.models import ActionItem
from events.models import Event
from gallery.models import Album, Photo as GalleryPhoto
from ministries import gallery_sync
from ministries.models import MinistryPhoto

from .base import MinistryTestCase, add_leader, add_member, image_upload, make_ministry, make_user


class TaskTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Хозяйство")
        self.leader = make_user("leader", first_name="Ведущий")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member", first_name="Участник")
        add_member(self.ministry, self.member)

    def test_the_leader_gives_a_task_and_the_member_is_told(self):
        self.client.force_login(self.leader)
        due = timezone.localdate() + timedelta(days=5)
        response = self.client.post(reverse("ministries:task_add", args=[self.ministry.slug]), {
            "title": "Купить лампады", "description": "Шесть штук", "assignee": self.member.pk,
            "due_date": due.isoformat()})
        self.assertRedirects(response, reverse("ministries:ministry_detail", args=[self.ministry.slug]) + "#tasks",
                             fetch_redirect_response=False)
        task = ActionItem.objects.get()
        self.assertEqual(task.ministry, self.ministry)
        self.assertEqual(task.assignee, self.member)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Купить лампады", mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].to, ["member@example.org"])
        self.assertIn(due.strftime("%d.%m.%Y"), mail.outbox[0].body)

    def test_a_task_goes_only_to_a_member(self):
        outsider = make_user("outsider")
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:task_add", args=[self.ministry.slug]),
                         {"title": "Дело", "assignee": outsider.pk})
        self.assertFalse(ActionItem.objects.exists())

    def test_members_do_not_give_tasks(self):
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:task_add", args=[self.ministry.slug]),
                         {"title": "Дело", "assignee": self.member.pk})
        self.assertFalse(ActionItem.objects.exists())

    def test_the_assignee_ticks_it_off_and_back(self):
        task = ActionItem.objects.create(title="Дело", ministry=self.ministry, assignee=self.member)
        self.client.force_login(self.member)
        url = reverse("ministries:task_toggle", args=[task.pk])
        self.client.post(url)
        task.refresh_from_db()
        self.assertEqual(task.status, ActionItem.Status.DONE)
        response = self.client.post(url, {"next": "dashboard"})
        self.assertRedirects(response, reverse("ministries:dashboard"))
        task.refresh_from_db()
        self.assertEqual(task.status, ActionItem.Status.OPEN)

    def test_someone_else_cannot_tick_it(self):
        task = ActionItem.objects.create(title="Дело", ministry=self.ministry, assignee=self.leader)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:task_toggle", args=[task.pk]))
        task.refresh_from_db()
        self.assertEqual(task.status, ActionItem.Status.OPEN)

    def test_only_the_leader_deletes(self):
        task = ActionItem.objects.create(title="Дело", ministry=self.ministry, assignee=self.member)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:task_delete", args=[task.pk]))
        self.assertTrue(ActionItem.objects.filter(pk=task.pk).exists())
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:task_delete", args=[task.pk]))
        self.assertFalse(ActionItem.objects.filter(pk=task.pk).exists())

    def test_a_council_task_is_not_the_portals(self):
        task = ActionItem.objects.create(title="Совет", assignee=self.leader)
        self.client.force_login(self.leader)
        self.assertEqual(self.client.post(reverse("ministries:task_toggle", args=[task.pk])).status_code, 404)
        self.assertEqual(self.client.post(reverse("ministries:task_delete", args=[task.pk])).status_code, 404)

    def test_the_dashboard_lists_my_tasks(self):
        ActionItem.objects.create(title="Протереть подсвечники", ministry=self.ministry, assignee=self.member)
        self.client.force_login(self.member)
        self.assertContains(self.client.get(reverse("ministries:dashboard")), "Протереть подсвечники")


class GalleryPageTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Убранство храма")
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member")
        add_member(self.ministry, self.member)

    def _photo(self, is_public=True, by=None):
        return MinistryPhoto.objects.create(ministry=self.ministry, image=image_upload(),
                                            uploaded_by=by or self.member, is_public=is_public)

    def test_a_member_uploads_several_photos(self):
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:ministry_gallery", args=[self.ministry.slug]), {
            "images": [image_upload("a.png"), image_upload("b.png")], "caption": "Престольный праздник",
            "is_public": "on"})
        self.assertEqual(MinistryPhoto.objects.filter(caption="Престольный праздник", is_public=True).count(), 2)

    def test_guests_see_only_the_open_photos(self):
        open_photo = self._photo(is_public=True)
        hidden = self._photo(is_public=False)
        self.client.force_login(make_user("guest"))
        response = self.client.get(reverse("ministries:ministry_gallery", args=[self.ministry.slug]))
        self.assertContains(response, f'id="photo-{open_photo.pk}"')
        self.assertNotContains(response, f'id="photo-{hidden.pk}"')
        self.assertIsNone(response.context["form"])

    def test_a_members_only_photo_is_a_404_for_guests(self):
        hidden = self._photo(is_public=False)
        open_photo = self._photo(is_public=True)
        self.assertEqual(self.client.get(reverse("ministries:photo", args=[hidden.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("ministries:photo", args=[open_photo.pk])).status_code, 200)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(reverse("ministries:photo", args=[hidden.pk])).status_code, 200)

    def test_a_closed_ministry_shows_guests_no_photo(self):
        photo = self._photo(is_public=True)
        self.ministry.is_private = True
        self.ministry.save()
        self.assertEqual(self.client.get(reverse("ministries:photo", args=[photo.pk])).status_code, 404)

    def test_the_uploader_switches_visibility_and_others_cannot(self):
        photo = self._photo(is_public=True)
        other = make_user("other")
        add_member(self.ministry, other)
        self.client.force_login(other)
        self.client.post(reverse("ministries:photo_visibility", args=[photo.pk]))
        photo.refresh_from_db()
        self.assertTrue(photo.is_public)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:photo_visibility", args=[photo.pk]))
        photo.refresh_from_db()
        self.assertFalse(photo.is_public)

    def test_the_leader_deletes_a_photo(self):
        photo = self._photo()
        self.client.force_login(self.leader)
        self.client.post(reverse("ministries:photo_delete", args=[photo.pk]))
        self.assertFalse(MinistryPhoto.objects.exists())


class GalleryMirrorTests(MinistryTestCase):
    """Ported from St Nina: a ministry's photos appear in a public album named
    after the ministry, once its leader switches publishing on."""

    def setUp(self):
        self.user = make_user("photog")
        self.ministry = make_ministry("Трапеза", publish_photos=True)

    def _add_photo(self, ministry=None, caption="", is_public=True):
        return MinistryPhoto.objects.create(ministry=ministry or self.ministry, image=image_upload(),
                                            caption=caption, uploaded_by=self.user, is_public=is_public)

    def _album(self):
        return Album.objects.get(ministry=self.ministry)

    def test_a_photo_is_mirrored_into_an_album_named_after_the_ministry(self):
        photo = self._add_photo(caption="После Литургии")
        mirror = MinistryPhoto.objects.get(pk=photo.pk).gallery_photo
        with translation.override("ru"):
            self.assertEqual(mirror.album.title, "Трапеза")
            self.assertEqual(mirror.caption, "После Литургии")
        self.assertTrue(mirror.is_approved)
        self.assertEqual(mirror.image.name, photo.image.name)  # the same file, not a copy
        self.assertTrue(self._album().is_active)

    def test_nothing_is_published_until_the_leader_says_so(self):
        quiet = make_ministry("Хор")
        photo = self._add_photo(ministry=quiet)
        self.assertFalse(GalleryPhoto.objects.exists())
        quiet.publish_photos = True
        quiet.save()
        self.assertIsNotNone(MinistryPhoto.objects.get(pk=photo.pk).gallery_photo)
        quiet.publish_photos = False
        quiet.save()
        self.assertFalse(GalleryPhoto.objects.exists())

    def test_the_album_holds_only_that_ministrys_photos(self):
        other = make_ministry("Сестричество", publish_photos=True)
        self._add_photo(caption="трапеза")
        self._add_photo(ministry=other, caption="сёстры")
        with translation.override("ru"):
            self.assertEqual([p.caption for p in self._album().photos.all()], ["трапеза"])

    def test_closing_a_ministry_withdraws_its_photos_and_hides_the_album(self):
        photo = self._add_photo()
        self.ministry.is_private = True
        self.ministry.save()
        self.assertFalse(hasattr(MinistryPhoto.objects.get(pk=photo.pk), "gallery_photo"))
        self.assertFalse(GalleryPhoto.objects.exists())
        self.assertFalse(self._album().is_active)

    def test_a_members_only_photo_is_not_published(self):
        self._add_photo(is_public=False)
        self.assertFalse(GalleryPhoto.objects.exists())

    def test_deleting_a_photo_removes_the_copy_and_hides_an_empty_album(self):
        photo = self._add_photo()
        photo.delete()
        self.assertFalse(GalleryPhoto.objects.exists())
        self.assertFalse(self._album().is_active)

    def test_an_office_un_approval_survives_a_later_sync(self):
        photo = self._add_photo()
        mirror = MinistryPhoto.objects.get(pk=photo.pk).gallery_photo
        mirror.is_approved = False
        mirror.save()
        gallery_sync.sync_all()
        mirror.refresh_from_db()
        self.assertFalse(mirror.is_approved)

    def test_sync_all_is_idempotent(self):
        self._add_photo()
        self._add_photo()
        gallery_sync.sync_all()
        gallery_sync.sync_all()
        self.assertEqual(GalleryPhoto.objects.count(), 2)
        self.assertEqual(Album.objects.count(), 1)

    def test_no_parishioner_is_named_publicly(self):
        self._add_photo()
        mirror = GalleryPhoto.objects.get()
        self.assertEqual(mirror.uploader_name, "")
        self.assertEqual(mirror.uploaded_by, self.user)

    def test_renaming_the_ministry_renames_the_album(self):
        self._add_photo()
        self.ministry.name = "Трапеза после Литургии"
        self.ministry.save()
        self.assertEqual(self._album().title_ru, "Трапеза после Литургии")

    def test_the_public_album_page_shows_the_photos(self):
        self._add_photo(caption="Воскресная трапеза")
        response = self.client.get(self._album().get_absolute_url())
        self.assertContains(response, "Воскресная трапеза")

    def test_the_ministry_pages_link_to_the_album(self):
        self._add_photo()
        url = self._album().get_absolute_url()
        self.client.force_login(make_user("visitor"))
        self.assertContains(self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug])), url)

    def test_the_command_reports_what_it_published(self):
        self._add_photo()
        out = StringIO()
        call_command("sync_ministry_gallery", stdout=out)
        self.assertIn("Трапеза", out.getvalue())
        self.assertIn("Опубликовано фотографий: 1", out.getvalue())

    def test_the_command_dry_run_changes_nothing(self):
        self.ministry.publish_photos = False
        self.ministry.save()
        self._add_photo()
        out = StringIO()
        call_command("sync_ministry_gallery", "--dry-run", stdout=out)
        self.assertIn("не публикуется", out.getvalue())
        self.assertFalse(GalleryPhoto.objects.exists())


class MinistryEventTests(MinistryTestCase):
    def setUp(self):
        self.ministry = make_ministry("Праздники")
        self.leader = make_user("leader")
        add_leader(self.ministry, self.leader)
        self.member = make_user("member")
        add_member(self.ministry, self.member)
        self.day = timezone.localdate() + timedelta(days=10)

    def _post(self, **extra):
        data = {"title": "Ярмарка", "date": self.day.isoformat(), "time": "12:30",
                "location": "Приходской зал", "description": "Пироги\nи чай"}
        data.update(extra)
        return self.client.post(reverse("ministries:event_add", args=[self.ministry.slug]), data)

    def test_the_leader_adds_an_event_and_it_is_public(self):
        self.client.force_login(self.leader)
        response = self._post()
        self.assertRedirects(response, reverse("ministries:ministry_detail", args=[self.ministry.slug]) + "#events",
                             fetch_redirect_response=False)
        event = Event.objects.get()
        self.assertEqual(event.ministry, self.ministry)
        self.assertEqual(event.title_ru, "Ярмарка")
        self.assertIn(event, Event.objects.upcoming())
        self.client.logout()
        self.assertContains(self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug])),
                            "Ярмарка")

    def test_written_under_english_it_still_fills_the_russian_fields(self):
        self.client.force_login(self.leader)
        with translation.override("en"):
            self._post(title="Ярмарка-2")
        self.assertEqual(Event.objects.get().title_ru, "Ярмарка-2")

    def test_members_cannot_add_events(self):
        self.client.force_login(self.member)
        self._post()
        self.assertFalse(Event.objects.exists())

    def test_the_leader_edits_and_deletes(self):
        event = Event.objects.create(title="Ярмарка", date=self.day, ministry=self.ministry)
        self.client.force_login(self.member)
        self.client.post(reverse("ministries:event_delete", args=[event.pk]))
        self.assertTrue(Event.objects.filter(pk=event.pk).exists())
        self.client.force_login(self.leader)
        self.assertEqual(self.client.get(reverse("ministries:event_edit", args=[event.pk])).status_code, 200)
        self.client.post(reverse("ministries:event_edit", args=[event.pk]),
                         {"title": "Осенняя ярмарка", "date": self.day.isoformat()})
        event.refresh_from_db()
        self.assertEqual(event.title_ru, "Осенняя ярмарка")
        self.client.post(reverse("ministries:event_delete", args=[event.pk]))
        self.assertFalse(Event.objects.filter(pk=event.pk).exists())

    def test_an_office_event_is_not_the_portals(self):
        event = Event.objects.create(title="Престольный праздник", date=self.day)
        self.client.force_login(self.leader)
        self.assertEqual(self.client.get(reverse("ministries:event_edit", args=[event.pk])).status_code, 404)

    def test_a_closed_ministrys_event_stays_off_the_public_list(self):
        self.ministry.is_private = True
        self.ministry.save()
        event = Event.objects.create(title="Собрание", date=self.day, ministry=self.ministry)
        self.assertNotIn(event, Event.objects.public())
        self.client.force_login(self.member)
        response = self.client.get(reverse("ministries:ministry_detail", args=[self.ministry.slug]))
        self.assertContains(response, "Собрание")
