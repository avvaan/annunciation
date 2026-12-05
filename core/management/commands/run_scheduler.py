"""Run the site's scheduled jobs (core/scheduler.py) in the foreground.

The ``scheduler`` service of docker-compose.yml runs this. Each job runs as
its own ``manage.py`` process, so a crash or a leak stays in that run, and a
job still running when its next time comes is not started twice. Output
goes to the container log: ``docker compose logs scheduler``.

    manage.py run_scheduler            # the loop
    manage.py run_scheduler --list     # the jobs and when each runs next
    manage.py run_scheduler --run NAME # run one job now, in the foreground
"""

import datetime
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.management import get_commands
from django.core.management.base import BaseCommand, CommandError

from core import scheduler


def state_path():
    return Path(getattr(settings, "SCHEDULER_STATE_FILE", "") or
                Path(settings.PRIVATE_MEDIA_ROOT).parent / "scheduler-state.json")


def heartbeat_path():
    return state_path().with_name("scheduler-heartbeat")


def load_state():
    try:
        raw = json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for name, stamp in raw.items():
        try:
            out[name] = datetime.datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
    return out


def save_state(state):
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: v.isoformat() for k, v in state.items()}, indent=1))
    os.replace(tmp, path)


class Command(BaseCommand):
    help = "Запускать регулярные задачи сайта по расписанию (core/scheduler.py)."

    def add_arguments(self, parser):
        parser.add_argument("--list", action="store_true", help="Показать задачи и ближайший запуск.")
        parser.add_argument("--run", metavar="NAME", help="Выполнить одну задачу сейчас и выйти.")

    # ── helpers ─────────────────────────────────────────────────────────────

    def _tz(self):
        return ZoneInfo(settings.TIME_ZONE)

    def _runnable(self, job):
        if job.command[0] not in get_commands():
            return False, "command not installed"
        try:
            if not job.enabled():
                return False, "disabled (not configured)"
        except Exception as exc:  # a broken check must not stop the loop
            return False, f"enabled() failed: {exc}"
        disabled = {n.strip() for n in os.environ.get("SCHEDULER_DISABLED_JOBS", "").split(",") if n.strip()}
        if job.name in disabled:
            return False, "SCHEDULER_DISABLED_JOBS"
        return True, ""

    def _log(self, message):
        now = datetime.datetime.now(self._tz()).strftime("%Y-%m-%d %H:%M:%S")
        self.stdout.write(f"[scheduler {now}] {message}")
        self.stdout.flush()

    def _argv(self, job):
        return [sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), *job.command]

    # ── modes ───────────────────────────────────────────────────────────────

    def handle(self, *args, **opts):
        for job in scheduler.JOBS:
            scheduler.parse_cron(job.cron)  # fail fast on a typo
        if opts["list"]:
            return self._list()
        if opts["run"]:
            return self._run_one(opts["run"])
        return self._loop()

    def _list(self):
        now = datetime.datetime.now(self._tz()).replace(second=0, microsecond=0)
        for job in scheduler.JOBS:
            ok, why = self._runnable(job)
            nxt = now + datetime.timedelta(minutes=1)
            for _ in range(60 * 24 * 32):
                if scheduler.matches(job.cron, nxt):
                    break
                nxt += datetime.timedelta(minutes=1)
            status = "on" if ok else f"off: {why}"
            self.stdout.write(f"{job.name:32} {job.cron:16} next {nxt:%a %Y-%m-%d %H:%M}  [{status}]")

    def _run_one(self, name):
        job = next((j for j in scheduler.JOBS if j.name == name), None)
        if job is None:
            raise CommandError(f"Нет задачи {name!r}. Список: --list")
        ok, why = self._runnable(job)
        if not ok:
            raise CommandError(f"{name}: {why}")
        rc = subprocess.call(self._argv(job), cwd=settings.BASE_DIR)
        state = load_state()
        state[job.name] = datetime.datetime.now(self._tz())
        save_state(state)
        if rc:
            raise CommandError(f"{name} exited with {rc}")

    def _loop(self):
        tz = self._tz()
        running = {}  # job name -> (Popen, started_at)
        stopping = []

        def stop(signum, frame):
            stopping.append(signum)

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)

        state = load_state()
        now = datetime.datetime.now(tz)
        # A job seen for the first time gets a baseline, so that from now on a
        # restart can tell a missed run from a fresh install.
        for job in scheduler.JOBS:
            state.setdefault(job.name, now)
        save_state(state)
        for job in scheduler.JOBS:
            ok, why = self._runnable(job)
            self._log(f"{job.name}: {job.cron}" + ("" if ok else f" (off: {why})"))

        def start(job, reason):
            ok, why = self._runnable(job)
            if not ok:
                return
            if job.name in running:
                self._log(f"{job.name}: still running, skipped ({reason})")
                return
            self._log(f"{job.name}: start ({reason})")
            proc = subprocess.Popen(self._argv(job), cwd=settings.BASE_DIR)
            running[job.name] = (proc, time.monotonic(), job)
            state[job.name] = datetime.datetime.now(tz)
            save_state(state)

        for job in scheduler.missed(scheduler.JOBS, now, state):
            start(job, "catch-up")

        last_minute = now.replace(second=0, microsecond=0)
        while not stopping:
            self._reap(running)
            try:
                heartbeat_path().touch()
            except OSError:
                pass
            time.sleep(1)
            now = datetime.datetime.now(tz).replace(second=0, microsecond=0)
            if now <= last_minute:
                continue
            # Every minute since the last check, so a slow tick never skips one.
            moment = last_minute + datetime.timedelta(minutes=1)
            while moment <= now:
                for job in scheduler.due(moment):
                    start(job, moment.strftime("%H:%M"))
                moment += datetime.timedelta(minutes=1)
            last_minute = now

        self._log("stopping: waiting up to 20s for running jobs")
        deadline = time.monotonic() + 20
        while running and time.monotonic() < deadline:
            self._reap(running)
            time.sleep(0.5)
        for name, (proc, _started, _job) in running.items():
            self._log(f"{name}: terminated")
            proc.terminate()

    def _reap(self, running):
        for name, (proc, started, job) in list(running.items()):
            rc = proc.poll()
            if rc is None:
                if time.monotonic() - started > job.timeout_minutes * 60:
                    self._log(f"{name}: over {job.timeout_minutes} min, killed")
                    proc.kill()
                    proc.wait()
                    del running[name]
                continue
            self._log(f"{name}: done" if rc == 0 else f"{name}: FAILED (exit {rc})")
            del running[name]
