from django.core.management.base import BaseCommand

from council.models import MembershipRequest, sync_portal_groups


class Command(BaseCommand):
    help = (
        "Пересобрать группы портала («Совет прихода», «Прихожанин») по статусу "
        "заявок на доступ. Безопасно запускать сколько угодно раз."
    )

    def handle(self, *args, **options):
        count = 0
        for mr in MembershipRequest.objects.select_related("user"):
            sync_portal_groups(mr)
            count += 1
        self.stdout.write(self.style.SUCCESS(f"Синхронизировано заявок: {count}."))
