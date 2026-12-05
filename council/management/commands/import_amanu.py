"""Import an amanu session folder from the server side.

The everyday route is the hook on the Mac (``scripts/amanu-upload.sh``), which
posts a meeting the moment amanu finishes with it. This command is the other
route: a folder copied onto the server, a backlog recorded before the hook was
set up, or a look at what a folder holds before anything is written.
"""

import os

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from council import amanu
from council.models import Meeting


class Command(BaseCommand):
    help = (
        'Import one amanu session folder (or every session under a folder) '
        'as a meeting recording with draft minutes.'
    )

    def add_arguments(self, parser):
        parser.add_argument('path', help='A session folder, or a folder of them with --all.')
        parser.add_argument('--all', action='store_true',
                            help='Treat PATH as the recordings root and import every '
                                 'session under it.')
        parser.add_argument('--meeting', type=int, default=None,
                            help='Attach to this meeting id instead of matching by date.')
        parser.add_argument('--with-audio', action='store_true',
                            help="Also upload the session's audio file, if it kept one.")
        parser.add_argument('--dry-run', action='store_true',
                            help='Read the folders and say what would happen.')

    def handle(self, *args, **opts):
        path = os.path.expanduser(opts['path'])
        if not os.path.isdir(path):
            raise CommandError(f'{path} is not a folder.')

        folders = self._folders(path) if opts['all'] else [path]
        if not folders:
            self.stdout.write('No amanu session folders found.')
            return

        meeting = None
        if opts['meeting']:
            if len(folders) > 1:
                raise CommandError('--meeting names one meeting; import one folder at a time.')
            try:
                meeting = Meeting.objects.get(pk=opts['meeting'])
            except Meeting.DoesNotExist as exc:
                raise CommandError(f'No meeting with id {opts["meeting"]}.') from exc

        imported = skipped = failed = 0
        for folder in folders:
            name = os.path.basename(folder.rstrip('/'))
            try:
                session = amanu.parse_session(amanu.read_folder(folder))
            except amanu.AmanuError as exc:
                self.stdout.write(self.style.WARNING(f'– {name}: {exc}'))
                skipped += 1
                continue

            self.stdout.write(f'{name}\n    {amanu.describe(session)}')
            if opts['dry_run']:
                key = amanu.session_key(session)
                from council.models import AudioRecording
                known = AudioRecording.objects.filter(external_id=key).exists()
                self.stdout.write(
                    '    already imported' if known else '    would import')
                continue

            audio_file = amanu.audio_path(folder) if opts['with_audio'] else None
            try:
                if audio_file:
                    with open(audio_file, 'rb') as fh:
                        recording, created = amanu.import_session(
                            session, meeting=meeting,
                            audio=File(fh, name=os.path.basename(audio_file)))
                else:
                    recording, created = amanu.import_session(session, meeting=meeting)
            except Exception as exc:  # noqa: BLE001 — report and carry on
                self.stdout.write(self.style.ERROR(f'    ✗ {exc}'))
                failed += 1
                continue

            if created:
                imported += 1
                protocol = (f' → protocol #{recording.protocol.pk}'
                            if recording.protocol else '')
                self.stdout.write(self.style.SUCCESS(
                    f'    ✓ recording #{recording.pk}{protocol}'))
                if recording.error:
                    self.stdout.write(self.style.WARNING(f'    ! {recording.error}'))
            else:
                skipped += 1
                self.stdout.write(f'    already imported as #{recording.pk}')

        if not opts['dry_run']:
            self.stdout.write(
                f'\n{imported} imported, {skipped} skipped, {failed} failed.')

    def _folders(self, root):
        """Every immediate subfolder that looks like an amanu session."""
        found = []
        for entry in sorted(os.listdir(root)):
            folder = os.path.join(root, entry)
            if not os.path.isdir(folder):
                continue
            if any(os.path.isfile(os.path.join(folder, f))
                   for f in ('transcript.json', 'transcript.md')):
                found.append(folder)
        return found
