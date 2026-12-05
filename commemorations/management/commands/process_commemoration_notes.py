"""Собрать ожидающие записки в пачку, сделать PDF и (по желанию) напечатать.

Перенесено с донора. Запускается по расписанию в субботу вечером — на
машине, которая видит принтер храма, если нужен --print. Без --print пачка
просто ждёт в админке: PDF скачивают и печатают, потом отмечают пачку
напечатанной («Отметить напечатанной» в списке пачек).
"""

import subprocess
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from commemorations.dates import next_liturgy_date
from commemorations.models import Commemoration, CommemorationBatch
from commemorations.pdf import render_batch_pdf
from commemorations.services import (
    active_sorokousts,
    collect_batch,
    mark_batch_printed,
    release_batch,
)


def _parse_service_date(value):
    if not value:
        return next_liturgy_date(timezone.localdate())
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise CommandError("Дата службы — в виде ГГГГ-ММ-ДД (--service-date).") from exc


def _print_pdf(pdf_path, printer_name=""):
    """Отдать PDF системе печати (lp или lpr) и вернуть её ответ."""
    command = getattr(settings, "COMMEMORATION_PRINT_COMMAND", "lp") or "lp"
    executable = Path(command).name

    args = [command]
    if printer_name:
        args.extend(["-P", printer_name] if executable == "lpr" else ["-d", printer_name])
    args.append(str(pdf_path))

    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    except OSError as exc:
        raise CommandError(f'Не удалось запустить команду печати "{command}": {exc}') from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError("Система печати не приняла PDF за минуту.") from exc

    output = (result.stdout or result.stderr or "").strip()
    if result.returncode != 0:
        raise CommandError(output or f"Команда печати завершилась с кодом {result.returncode}.")
    return output


class Command(BaseCommand):
    help = (
        "Собрать ожидающие записки и все действующие сорокоусты в пачку, сделать PDF "
        "и при --print отправить его на принтер. Запускать в субботу вечером."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--service-date",
            help="Дата литургии для шапки листа (ГГГГ-ММ-ДД). По умолчанию — ближайшая литургия.",
        )
        parser.add_argument(
            "--print", action="store_true", dest="print_pdf",
            help="Отправить PDF на принтер через lp/lpr и отметить пачку напечатанной.",
        )
        parser.add_argument(
            "--printer", default="",
            help="Очередь принтера. По умолчанию — COMMEMORATION_PRINTER_NAME.",
        )
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Только показать, что попадёт в пачку, — без PDF и печати.",
        )

    def handle(self, *args, **opts):
        service_date = _parse_service_date(opts.get("service_date"))
        pending = [
            note for note in Commemoration.objects.filter(
                status=Commemoration.Status.PENDING,
            ).order_by("submitted_at", "pk")
            if note.is_active
        ]
        single = [note for note in pending if not note.is_sorokoust]
        sorokousts = active_sorokousts()

        if not single and not sorokousts:
            self.stdout.write("Нет записок для печати.")
            return

        self.stdout.write(
            f"Записок к печати: {len(single)}, действующих сорокоустов: {len(sorokousts)} "
            f"— к литургии {service_date:%d.%m.%Y}."
        )
        if opts["dry_run"]:
            self.stdout.write(self.style.SUCCESS("[dry-run] Пачка не собрана, ничего не напечатано."))
            return

        batch = collect_batch(single, service_date=service_date)
        try:
            render_batch_pdf(batch)
        except Exception as exc:  # noqa: BLE001
            release_batch(batch, exc)
            raise CommandError(f"Не удалось сделать PDF: {exc}") from exc

        batch.refresh_from_db()
        self.stdout.write(self.style.SUCCESS(f"PDF готов: пачка №{batch.pk}, {batch.pdf_file.name}"))

        if not opts["print_pdf"]:
            self.stdout.write(
                "Печать пропущена. Добавьте --print, чтобы отправить PDF на принтер, "
                "или отметьте пачку напечатанной в админке после печати."
            )
            return

        printer_name = opts["printer"] or getattr(settings, "COMMEMORATION_PRINTER_NAME", "")
        try:
            job = _print_pdf(batch.pdf_file.path, printer_name=printer_name)
        except CommandError as exc:
            batch.status = CommemorationBatch.Status.FAILED
            batch.error_message = str(exc)
            batch.printer_name = printer_name
            batch.save(update_fields=["status", "error_message", "printer_name"])
            raise CommandError(
                f"{exc} PDF пачки №{batch.pk} лежит в админке: напечатайте его вручную "
                "и отметьте пачку напечатанной."
            ) from exc

        mark_batch_printed(
            batch, printed_at=timezone.now(), printer_name=printer_name, print_job_id=job,
        )
        self.stdout.write(self.style.SUCCESS(
            f"Пачка №{batch.pk} напечатана" + (f" на {printer_name}." if printer_name else ".")
        ))
