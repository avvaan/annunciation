#!/usr/bin/env bash
# Nightly backup of the home-server site (deploy/crontab.example).
#
#   bash deploy/backup.sh
#
# Two files per run, both in BACKUP_DIR:
#   annunciation-YYYY-MM-DD_HHMM.dump  the database: pg_dump inside the db
#                                      container, compressed custom format
#                                      (restore with deploy/restore.sh)
#   files-YYYY-MM-DD_HHMM.tar.gz       the uploaded files from the data
#                                      volume: media/ (photos, publication
#                                      PDFs) and private_media/ (ministry
#                                      documents, commemoration PDFs)
# The newest BACKUP_KEEP of each are kept.
#
# Settings, from the environment (crontab.example sets them):
#   BACKUP_DIR     where the files go          default: ~/backups/annunciation
#   BACKUP_KEEP    how many of each to keep    default: 14
#   RCLONE_REMOTE  off-site copy, e.g. "gdrive:annunciation-backups" — an
#                  rclone remote set up with `rclone config`. Empty → skipped.
set -euo pipefail
cd "$(dirname "$0")/.."

BACKUP_DIR="${BACKUP_DIR:-$HOME/backups/annunciation}"
BACKUP_KEEP="${BACKUP_KEEP:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-}"

mkdir -p "$BACKUP_DIR"
stamp=$(date +%Y-%m-%d_%H%M)
file="$BACKUP_DIR/annunciation-$stamp.dump"
files="$BACKUP_DIR/files-$stamp.tar.gz"
partial="$file.partial"
files_partial="$files.partial"
trap 'rm -f "$partial" "$files_partial"' EXIT

# -T: no terminal, so the binary dump passes through untouched.
docker compose exec -T db sh -c \
    'pg_dump --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" --format=custom' \
    > "$partial"

# An empty or unreadable file is not a backup.
if [ ! -s "$partial" ] || ! docker compose exec -T db pg_restore --list < "$partial" > /dev/null; then
    echo "backup FAILED: the dump is empty or unreadable" >&2
    exit 1
fi
mv "$partial" "$file"
echo "backup saved: $file ($(du -h "$file" | cut -f1))"

# The uploaded files. A failure here does not undo the database backup above.
if docker compose exec -T web tar -czf - -C /data . > "$files_partial" &&
   gzip -t "$files_partial"; then
    mv "$files_partial" "$files"
    echo "files saved: $files ($(du -h "$files" | cut -f1))"
else
    echo "files backup FAILED (the database backup is fine)" >&2
    files=""
fi

# Keep the newest BACKUP_KEEP files of each kind (names sort by date).
for pattern in 'annunciation-*.dump' 'files-*.tar.gz'; do
    find "$BACKUP_DIR" -maxdepth 1 -name "$pattern" | sort -r | tail -n +"$((BACKUP_KEEP + 1))" |
    while IFS= read -r old; do
        rm -f -- "$old"
        echo "removed old backup: $old"
    done
done

# Optional copy outside the house.
if [ -z "$RCLONE_REMOTE" ]; then
    echo "off-site copy skipped: RCLONE_REMOTE is not set"
elif ! command -v rclone > /dev/null; then
    echo "off-site copy skipped: rclone is not installed"
else
    for f in "$file" $files; do
        if rclone copy "$f" "$RCLONE_REMOTE"; then
            echo "off-site copy: $RCLONE_REMOTE/$(basename "$f")"
        else
            echo "off-site copy FAILED (the local backup is fine): rclone copy to $RCLONE_REMOTE" >&2
            exit 1
        fi
    done
fi

# A failed files backup still fails the run, so the log shows it.
[ -n "$files" ]
