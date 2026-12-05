from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from council.ai_minutes import process_recording
from council.models import AudioRecording

# A recording made in the browser is processed by the request that uploaded
# it; give that request a head start so cron does not pick the same row.
FRESH_UPLOAD_GRACE = timedelta(minutes=2)


class Command(BaseCommand):
    help = (
        "Расшифровать записи заседаний из очереди и составить черновики протоколов. "
        "Запускается по расписанию (cron) или вручную после загрузки."
    )

    def add_arguments(self, parser):
        parser.add_argument("--retry-failed", action="store_true",
                            help="Заодно повторить записи, которые раньше не обработались.")
        parser.add_argument("--retry-stuck", action="store_true",
                            help="Заодно повторить записи, застрявшие в «обрабатывается» "
                                 "(например, после прерванного запуска).")

    def handle(self, *args, **opts):
        statuses = [AudioRecording.Status.UPLOADED]
        if opts["retry_failed"]:
            statuses.append(AudioRecording.Status.FAILED)
        if opts["retry_stuck"]:
            statuses.append(AudioRecording.Status.PROCESSING)
        queue = list(
            AudioRecording.objects.filter(status__in=statuses)
            .exclude(status=AudioRecording.Status.UPLOADED,
                     created_at__gt=timezone.now() - FRESH_UPLOAD_GRACE)
            .order_by("created_at")
        )
        if not queue:
            self.stdout.write("Очередь пуста.")
            return

        for rec in queue:
            # Claim the row, so two overlapping runs never process one recording twice.
            claimed = AudioRecording.objects.filter(pk=rec.pk, status=rec.status).update(
                status=AudioRecording.Status.PROCESSING,
            )
            if not claimed:
                continue
            size_mb = (rec.file.size // (1024 * 1024)) if rec.file else 0
            self.stdout.write(f"Запись {rec.pk} ({rec.meeting}, {size_mb} МБ)…")
            try:
                protocol = process_recording(rec)
                self.stdout.write(self.style.SUCCESS(f"  ✓ черновик протокола #{protocol.pk}."))
            except Exception as exc:  # noqa: BLE001
                self.stdout.write(self.style.ERROR(f"  ✗ ошибка: {exc}"))
