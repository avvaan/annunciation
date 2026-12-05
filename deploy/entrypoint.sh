#!/bin/sh
# Start of the web container (Dockerfile ENTRYPOINT).
# With MIGRATE_ON_START=1 (docker-compose.yml) it first does what Render's
# Build Command did on every deploy: migrate, then seed_parish. seed_parish
# only fills empty fields, so what the secretary edited in the admin stays
# (DEPLOY.md). Then the command — gunicorn unless another is given.
set -e

if [ "${MIGRATE_ON_START:-0}" = "1" ]; then
    python manage.py migrate --noinput
    python manage.py seed_parish
fi

exec "$@"
