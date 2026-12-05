# The site's image for the home server mimi (docker-compose.yml). Render
# builds from its own Build/Start commands (DEPLOY.md) and does not use this.
# Python 3.11, as PYTHON_VERSION on Render.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# ffmpeg: council recordings are compressed before transcription
# (council/ai_minutes.py); without it long meetings may exceed the
# transcription services' upload limits.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Dependencies first, so a code change does not reinstall them.
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Static files are collected into the image; WhiteNoise serves them with
# hashed names (manifest storage, as on Render). No database is needed here.
# The English catalogue (locale/en/LC_MESSAGES/django.mo) is committed, so
# there is no compilemessages step.
RUN python manage.py collectstatic --noinput

# The code stays owned by root and read-only for the user the site runs as.
# /data is the volume for uploaded files (media/ and private_media/); created
# here owned by the app user, so a new Docker volume takes that ownership.
# The user gets a home: gunicorn (25+) keeps its control socket in ~/.gunicorn.
RUN groupadd --system app && useradd --system --gid app --create-home --home-dir /home/app app \
    && mkdir -p /data/media /data/private_media && chown -R app:app /data
USER app

EXPOSE 8000

# deploy/entrypoint.sh first runs what Render's Build Command ran (migrate,
# seed_parish) when MIGRATE_ON_START=1 (docker-compose.yml sets it), then the
# command below.
ENTRYPOINT ["/bin/sh", "/app/deploy/entrypoint.sh"]
CMD ["gunicorn", "annunciation.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "2", "--threads", "4", "--timeout", "60", \
     "--max-requests", "1000", "--max-requests-jitter", "100", \
     "--worker-tmp-dir", "/dev/shm"]
