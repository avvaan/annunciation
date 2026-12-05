#!/bin/sh
# Send one finished amanu meeting to the parish site (council portal).
#
# amanu runs this after it has recorded, transcribed, named the speakers and
# summarised a meeting, handing it the session folder as the only argument.
# Put it on the Mac and name it in ~/.config/amanu/config.json:
#
#     { "on_stop": "/Users/<you>/bin/amanu-upload.sh" }
#
# It is also fine to run by hand on a folder that never went up:
#
#     amanu-upload.sh ~/Recordings/2026.09.15-1900\ Council
#
# Posting the same meeting twice is harmless — the site knows the session by
# the moment it started and answers "created": false the second time.
#
# Written in /bin/sh with curl because that is what every Mac already has.
# Full instructions: AMANU.md in the site's repository.

set -eu

SESSION="${1:-}"
if [ -z "$SESSION" ] || [ ! -d "$SESSION" ]; then
    echo "usage: $(basename "$0") <session folder>" >&2
    exit 64
fi

# Where the site lives. Override in the environment to test against a staging
# copy, or to point at a site that has moved.
SITE="${AMANU_SITE_URL:-https://annon.citrustack.com}"
ENDPOINT="${SITE%/}/council/amanu/ingest/"

# The token the site checks. Keep it in a file nobody else can read
# (chmod 600) rather than in the config, which is world-readable.
TOKEN_FILE="${AMANU_SITE_TOKEN_FILE:-$HOME/.config/amanu/annunciation-token}"
if [ -n "${AMANU_SITE_TOKEN:-}" ]; then
    TOKEN="$AMANU_SITE_TOKEN"
elif [ -r "$TOKEN_FILE" ]; then
    TOKEN="$(tr -d '\r\n' < "$TOKEN_FILE")"
else
    echo "amanu-upload: no token — put one in $TOKEN_FILE (chmod 600)" >&2
    exit 78
fi

# Send the audio as well? Off by default, and deliberately: the transcript is
# what the minute book needs, an hour of meeting is a large upload over a
# parish line, and a recording of people speaking freely is better left on the
# Mac that made it. AMANU_SEND_AUDIO=1 overrides for a meeting worth keeping.
SEND_AUDIO="${AMANU_SEND_AUDIO:-0}"

LOG="$SESSION/upload.log"
say() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" >> "$LOG"; }

# The transcript is the one file worth waiting for. amanu writes
# transcript.json last, as its own "this session is finished" marker, so its
# absence means the meeting is still being processed (or failed) and there is
# nothing to send yet.
if [ ! -f "$SESSION/transcript.json" ] && [ ! -f "$SESSION/transcript.md" ]; then
    say "skipped — no transcript yet"
    exit 0
fi

set -- --silent --show-error --fail-with-body \
    --max-time 600 --retry 3 --retry-delay 5 --retry-connrefused \
    -H "X-Amanu-Token: $TOKEN"

for pair in meta:meta.json transcript_json:transcript.json \
            transcript_md:transcript.md speakers:speakers.json \
            summary:summary.md; do
    field="${pair%%:*}"
    file="${pair#*:}"
    [ -f "$SESSION/$file" ] && set -- "$@" -F "$field=@$SESSION/$file"
done

if [ "$SEND_AUDIO" = "1" ]; then
    for audio in audio.m4a audio.mp4 audio.wav; do
        if [ -f "$SESSION/$audio" ]; then
            set -- "$@" -F "audio=@$SESSION/$audio"
            break
        fi
    done
fi

say "posting to $ENDPOINT"
if reply="$(curl "$@" "$ENDPOINT" 2>&1)"; then
    say "ok: $reply"
    printf '%s\n' "$reply"
else
    status=$?
    say "failed (curl $status): $reply"
    printf 'amanu-upload: %s\n' "$reply" >&2
    exit 1
fi
