"""Sync parishioners from ChMeetings via the Developer API.

Pulls People from ChMeetings and upserts them as site accounts so a single
contact list feeds the council/parishioner mailings. New people are created
active with an approved parishioner membership request (so they join the
«Прихожанин» group and mailings reach them); existing
accounts get changed fields (email, phone, address, …) refreshed. Idempotent,
so it is safe to run on a schedule.

    python manage.py sync_chmeetings --dry-run     # report only, write nothing
    python manage.py sync_chmeetings               # create new + update changed
    python manage.py sync_chmeetings --no-update   # only add new people
    python manage.py sync_chmeetings --inspect     # print the raw API field names

Requires CHMEETINGS_API_KEY in the environment (ChMeetings Growth plan).
"""

import json

from django.core.management.base import BaseCommand, CommandError

from council.chmeetings import ChMeetingsClient, ChMeetingsError
from council.models import GROUP_PARISHIONER
from council.people_import import (
    DEFAULT_PASSWORD,
    apply_people_sync,
    candidate_from_record,
    preview_people_sync,
)


class Command(BaseCommand):
    help = 'Sync parishioners from ChMeetings (Developer API) into site accounts.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Report New/Changed counts without writing.')
        parser.add_argument('--no-update', action='store_true',
                            help='Only create new people; leave existing accounts untouched.')
        parser.add_argument('--inspect', action='store_true',
                            help='Print the raw field names ChMeetings returns, then exit.')
        parser.add_argument('--password', default=DEFAULT_PASSWORD,
                            help='Пароль для новых учётных записей. Без него пароль не задаётся: '
                                 'человек входит после сброса пароля.')
        parser.add_argument('--limit', type=int, default=0,
                            help='Process at most N people (0 = all).')

    def handle(self, *args, **opts):
        client = ChMeetingsClient()
        if not client.configured:
            raise CommandError(
                'CHMEETINGS_API_KEY is not set. Add it to the environment first '
                '(ChMeetings → Integrations → Developer API).'
            )

        if opts['inspect']:
            return self._inspect(client)

        try:
            records = list(client.fetch_people())
        except ChMeetingsError as exc:
            raise CommandError(str(exc))

        if opts['limit']:
            records = records[:opts['limit']]

        candidates = [candidate_from_record(r) for r in records]
        preview = preview_people_sync(candidates)

        self.stdout.write(
            f'Fetched {len(records)} people from ChMeetings. '
            f'New: {len(preview["new_people"])}, '
            f'changed: {len(preview["changed"])}, '
            f'unchanged: {preview["unchanged"]}, '
            f'blank: {preview["blank"]}.'
        )

        if opts['dry_run']:
            self._report_changes(preview['changed'])
            self.stdout.write(self.style.WARNING('[dry-run] Nothing was written.'))
            return

        result = apply_people_sync(
            preview['new_people'],
            [] if opts['no_update'] else preview['changed'],
            password=opts['password'],
            add_group=GROUP_PARISHIONER,
        )
        self.stdout.write(self.style.SUCCESS(
            f'Done. Created {result["created"]} new account(s) added to the '
            f'{GROUP_PARISHIONER} group; updated {result["updated"]} existing '
            f'({result["fields_changed"]} field(s)); '
            f'skipped {result["email_exists"]} email duplicate(s).'
        ))

    def _report_changes(self, changed, samples=6):
        """Break down which fields drive the 'changed' count, with examples.

        A high 'changed' count with zero 'unchanged' usually means one field
        formats differently between the API and stored data — this surfaces it.
        """
        if not changed:
            return
        from collections import Counter
        counter = Counter()
        for item in changed:
            for change in item['changes']:
                counter[change['field']] += 1

        self.stdout.write('\nFields driving the "changed" count (field: # of people):')
        for field, count in counter.most_common():
            self.stdout.write(f'  {field}: {count}')

        self.stdout.write(f'\nExamples (first {samples}):')
        for item in changed[:samples]:
            candidate = item['candidate']
            name = f'{candidate["first_name"]} {candidate["last_name"]}'.strip() or candidate['email']
            self.stdout.write(f'  {name}:')
            for change in item['changes']:
                old = change['old'] if change['old'] not in (None, '') else '(empty)'
                new = change['new'] if change['new'] not in (None, '') else '(empty)'
                self.stdout.write(f'      {change["field"]}: {old!r} -> {new!r}')

    def _inspect(self, client):
        try:
            payload = client.sample()
        except ChMeetingsError as exc:
            raise CommandError(str(exc))
        people = client._extract_list(payload)
        if not people:
            self.stdout.write('No people returned. Raw payload:')
            self.stdout.write(json.dumps(payload, indent=2, default=str)[:2000])
            return
        first = people[0]
        self.stdout.write(self.style.SUCCESS(
            f'ChMeetings returned {len(people)} person(s) on page 1.'
        ))
        self.stdout.write('Field names on the first person:')
        for key in sorted(first.keys()):
            self.stdout.write(f'  {key!r}: {str(first[key])[:60]!r}')
        self.stdout.write('\nMapped to a candidate:')
        self.stdout.write(json.dumps(candidate_from_record(first), indent=2, default=str))
