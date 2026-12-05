import datetime
import json
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.management import call_command, get_commands
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from core import scheduler
from core.scheduler import Job

NY = ZoneInfo("America/New_York")


def at(y, m, d, hh, mm):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=NY)


class CronTests(SimpleTestCase):
    def test_every_ten_minutes(self):
        self.assertTrue(scheduler.matches("*/10 * * * *", at(2026, 12, 5, 9, 40)))
        self.assertFalse(scheduler.matches("*/10 * * * *", at(2026, 12, 5, 9, 41)))

    def test_saturday_evening(self):
        # 2026-12-05 is a Saturday.
        self.assertTrue(scheduler.matches("0 19 * * 6", at(2026, 12, 5, 19, 0)))
        self.assertFalse(scheduler.matches("0 19 * * 6", at(2026, 12, 6, 19, 0)))

    def test_sunday_is_0_and_7(self):
        sunday = at(2026, 12, 6, 8, 0)
        self.assertTrue(scheduler.matches("0 8 * * 0", sunday))
        self.assertTrue(scheduler.matches("0 8 * * 7", sunday))

    def test_lists_and_ranges(self):
        self.assertTrue(scheduler.matches("5 8,20 * * 1-5", at(2026, 12, 7, 20, 5)))  # Monday
        self.assertFalse(scheduler.matches("5 8,20 * * 1-5", at(2026, 12, 5, 20, 5)))  # Saturday

    def test_day_of_month_or_week(self):
        # Both restricted: either is enough, as in cron.
        self.assertTrue(scheduler.matches("0 9 1 * 1", at(2026, 12, 1, 9, 0)))   # the 1st, a Tuesday
        self.assertTrue(scheduler.matches("0 9 1 * 1", at(2026, 12, 7, 9, 0)))   # a Monday

    def test_bad_expressions(self):
        for bad in ("* * * *", "60 * * * *", "*/0 * * * *", "a * * * *"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                scheduler.parse_cron(bad)

    def test_every_job_parses_and_names_a_command(self):
        commands = get_commands()
        names = [job.name for job in scheduler.JOBS]
        self.assertEqual(len(names), len(set(names)))
        for job in scheduler.JOBS:
            scheduler.parse_cron(job.cron)
            self.assertIn(job.command[0], commands, job.name)


class CatchUpTests(SimpleTestCase):
    job = Job("weekly", "0 19 * * 6", ("check",), catch_up_hours=12)

    def test_missed_after_restart(self):
        now = at(2026, 12, 5, 21, 0)
        last = {"weekly": at(2026, 11, 28, 19, 0)}
        self.assertEqual(scheduler.missed([self.job], now, last), [self.job])

    def test_not_missed_when_it_ran(self):
        now = at(2026, 12, 5, 21, 0)
        last = {"weekly": at(2026, 12, 5, 19, 0, )}
        self.assertEqual(scheduler.missed([self.job], now, last), [])

    def test_outside_the_window_waits(self):
        now = at(2026, 12, 6, 9, 0)  # 14 hours late
        last = {"weekly": at(2026, 11, 28, 19, 0)}
        self.assertEqual(scheduler.missed([self.job], now, last), [])

    def test_fresh_install_does_not_fire(self):
        self.assertEqual(scheduler.missed([self.job], at(2026, 12, 5, 21, 0), {}), [])

    def test_due(self):
        self.assertEqual(scheduler.due(at(2026, 12, 5, 19, 0), [self.job]), [self.job])
        self.assertEqual(scheduler.due(at(2026, 12, 5, 19, 1), [self.job]), [])


class CommandTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        override = override_settings(SCHEDULER_STATE_FILE=str(Path(self.tmp.name) / "state.json"))
        override.enable()
        self.addCleanup(override.disable)

    def test_list(self):
        out = StringIO()
        call_command("run_scheduler", "--list", stdout=out)
        text = out.getvalue()
        self.assertIn("process_audio", text)
        # Without an API key the ChMeetings sync is listed as off.
        self.assertIn("sync_chmeetings", text)
        self.assertIn("off: disabled", text)

    def test_run_one_records_the_run(self):
        jobs = (Job("demo", "0 0 * * *", ("check",)),)
        with mock.patch.object(scheduler, "JOBS", jobs), \
                mock.patch("core.management.commands.run_scheduler.subprocess.call", return_value=0) as call:
            call_command("run_scheduler", "--run", "demo", stdout=StringIO())
        argv = call.call_args[0][0]
        self.assertEqual(argv[-1], "check")
        state = json.loads((Path(self.tmp.name) / "state.json").read_text())
        self.assertIn("demo", state)

    def test_run_unknown_or_disabled(self):
        with self.assertRaises(CommandError):
            call_command("run_scheduler", "--run", "nope", stdout=StringIO())
        with self.assertRaises(CommandError):
            call_command("run_scheduler", "--run", "sync_chmeetings", stdout=StringIO())

    def test_disabled_by_env(self):
        jobs = (Job("demo", "0 0 * * *", ("check",)),)
        with mock.patch.object(scheduler, "JOBS", jobs), \
                mock.patch.dict("os.environ", {"SCHEDULER_DISABLED_JOBS": "demo"}), \
                self.assertRaises(CommandError):
            call_command("run_scheduler", "--run", "demo", stdout=StringIO())
