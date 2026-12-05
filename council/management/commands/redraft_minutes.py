from django.core.management.base import BaseCommand

from council.ai_minutes import DRAFT_TITLE_PREFIX, SUMMARY_TITLE_PREFIX, draft_minutes, draft_title
from council.models import AudioRecording


class Command(BaseCommand):
    help = (
        "Заново составить черновики протоколов по уже сохранённым расшифровкам "
        "(без повторной расшифровки). Нужен после смены промпта или когда сессия "
        "amanu пришла без настроенной модели."
    )

    def add_arguments(self, parser):
        parser.add_argument("ids", nargs="*", type=int,
                            help="ID записей (по умолчанию все готовые).")

    def handle(self, *args, **opts):
        qs = AudioRecording.objects.filter(
            status=AudioRecording.Status.DONE,
        ).exclude(transcript="").exclude(protocol=None)
        if opts["ids"]:
            qs = qs.filter(pk__in=opts["ids"])
        if not qs:
            self.stdout.write("Нет записей с расшифровкой и протоколом.")
            return

        for rec in qs:
            self.stdout.write(f"Запись {rec.pk} → протокол #{rec.protocol_id}…")
            try:
                drafted = draft_minutes(rec.transcript, rec.meeting)
            except Exception as exc:  # noqa: BLE001
                self.stdout.write(self.style.ERROR(f"  ✗ ошибка: {exc}"))
                continue
            proto = rec.protocol
            proto.body = drafted["body"]
            proto.decisions = drafted["decisions"]
            fields = ["body", "decisions"]
            # An amanu session imported while no drafting model was configured
            # carries amanu's summary and says so in its title. Now that a
            # model has written real minutes, the title would be a lie.
            if proto.title.startswith(SUMMARY_TITLE_PREFIX):
                proto.title = draft_title(rec.meeting, DRAFT_TITLE_PREFIX)
                fields.append("title")
                if rec.error:
                    rec.error = ""
                    rec.save(update_fields=["error"])
            proto.save(update_fields=fields)
            self.stdout.write(self.style.SUCCESS("  ✓ готово."))
