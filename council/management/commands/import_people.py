"""Import parishioners from a ChMeetings "People" .xlsx export as plain users.

Each person becomes an active User (first/last/email) plus a ParishProfile
holding every other column. Without --password the account gets no usable
password: the person signs in after a password reset. Idempotent: rows whose Person Id was already
imported, or whose email already belongs to an existing account, are skipped.

Usage:
    python manage.py import_people "/path/People.xlsx"
    python manage.py import_people "/path/People.xlsx" --password somepass --dry-run
"""

from django.core.management.base import BaseCommand, CommandError

from council.people_import import (
    DEFAULT_PASSWORD,
    PeopleImportError,
    create_people_from_candidates,
    preview_people_import,
)


class Command(BaseCommand):
    help = 'Import parishioners from a ChMeetings People .xlsx export as users.'

    def add_arguments(self, parser):
        parser.add_argument('path', help='Path to the .xlsx file.')
        parser.add_argument(
            '--password',
            default=DEFAULT_PASSWORD,
            help='Пароль для новых учётных записей. Без него пароль не задаётся: '
                 'человек входит после сброса пароля.',
        )
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report without writing.')

    def handle(self, *args, **opts):
        try:
            preview = preview_people_import(opts['path'])
        except PeopleImportError as exc:
            raise CommandError(str(exc))

        new_people = preview['new_people']
        if opts['dry_run']:
            created = len(new_people)
            prefix = '[dry-run] '
            result = {
                'created': created,
                'already_imported': preview['skipped']['already_imported'],
                'email_exists': preview['skipped']['email_exists'],
                'blank': preview['skipped']['blank'],
            }
        else:
            prefix = ''
            result = create_people_from_candidates(new_people, password=opts['password'])

        duplicate_in_file = preview['skipped']['duplicate_in_file']
        self.stdout.write(self.style.SUCCESS(
            f'{prefix}Done. {result["created"]} user(s) created, '
            f'{result["already_imported"]} already imported, '
            f'{result["email_exists"]} skipped (email already in use), '
            f'{result["blank"]} blank row(s), '
            f'{duplicate_in_file} duplicate row(s) inside the file.'
        ))
