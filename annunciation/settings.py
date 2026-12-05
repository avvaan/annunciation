"""
Django settings for the Annunciation of the Most Holy Theotokos parish site
(Jacksonville, FL).
"""

import os
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    "SECRET_KEY", "django-insecure-#z^x81@&uap#*j+2-dd0r(&tb(rkslt$pjuiva%($f()agkwwh"
)

DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"

ALLOWED_HOSTS = [h for h in os.environ.get("ALLOWED_HOSTS", "*").split(",") if h]
CSRF_TRUSTED_ORIGINS = [
    o for o in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if o
]

# Render sets this to the service's *.onrender.com hostname; add it automatically
# so ALLOWED_HOSTS/CSRF_TRUSTED_ORIGINS don't need to be set by hand for it.
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RENDER_EXTERNAL_HOSTNAME}")

# Render terminates TLS at its proxy and talks plain HTTP to the app.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True


# Application definition

INSTALLED_APPS = [
    "modeltranslation",
    # ── admin ── the parish's own AdminSite (core/admin_site.py) in place of
    # "django.contrib.admin": admin.site is ParishAdminSite, every
    # @admin.register keeps working.
    "core.admin_config.ParishAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_ckeditor_5",
    "core",
    "services",
    "publications",
    "building",
    "school",
    "history",
    "newsletter",
    "blog",  # blog + sermons (port of St Nina)
    "ministries",
    "council",
    "commemorations",
    # ── content: news, events, photo gallery + videos ──
    "news",
    "events",
    "gallery",
    "visits",  # ── admin ── the site's own visit counter (panel on the admin index)
    # ── chat ── the parish chat bot
    "chat",
    # ── chat ── the phone app's JSON API (/api/v1/) and its push notices
    "api",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # ── admin ── counts public page views; keep it LAST, so request.user and
    # the language are already set when it looks at the finished response.
    "visits.middleware.VisitCounterMiddleware",
]

ROOT_URLCONF = "annunciation.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
                "core.context_processors.site_settings",
                # ── chat ── whether to show the floating chat (chat/_widget.html)
                "chat.context_processors.chat_bot",
            ],
        },
    },
]

WSGI_APPLICATION = "annunciation.wsgi.application"


# Database
# DATABASE_URL is set automatically by Render when a Postgres instance is
# attached to this service; without it, falls back to local sqlite.

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}


# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# Internationalization
# Russian is the primary language (unprefixed URLs), English is secondary (/en/...).

LANGUAGE_CODE = "ru"

LANGUAGES = [
    ("ru", "Русский"),
    ("en", "English"),
]

LOCALE_PATHS = [BASE_DIR / "locale"]

TIME_ZONE = "America/New_York"

USE_I18N = True
USE_THOUSAND_SEPARATOR = True

USE_TZ = True

# django-modeltranslation: Russian is the source of truth, English falls back to it.
MODELTRANSLATION_DEFAULT_LANGUAGE = "ru"
MODELTRANSLATION_LANGUAGES = ("ru", "en")
MODELTRANSLATION_FALLBACK_LANGUAGES = ("ru",)
MODELTRANSLATION_CUSTOM_FIELDS = ("CKEditor5Field",)


# Static / media files

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Uploaded media (schedule/publication PDFs, ministry documents, photos) must
# live on storage that outlives the container:
# - on the home server mimi, DATA_DIR=/data is a Docker volume
#   (docker-compose.yml);
# - on Render, RENDER_DISK_MOUNT_PATH is the mount path of a Render Disk
#   (e.g. "/var/data"); without one, uploads are lost on every redeploy.
_media_root = Path(
    os.environ.get("DATA_DIR") or os.environ.get("RENDER_DISK_MOUNT_PATH") or BASE_DIR
)

MEDIA_URL = "media/"
MEDIA_ROOT = _media_root / "media"

# Private, non-web-served storage for ministry documents (membership/leader-gated
# downloads only, never served directly by the webserver).
PRIVATE_MEDIA_ROOT = _media_root / "private_media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "ministries:login"
LOGIN_REDIRECT_URL = "ministries:ministry_list"


# django-ckeditor-5

CKEDITOR_5_FILE_STORAGE = "django.core.files.storage.FileSystemStorage"
CKEDITOR_5_CONFIGS = {
    "default": {
        "toolbar": [
            "heading", "|", "bold", "italic", "link", "bulletedList",
            "numberedList", "blockQuote", "|", "undo", "redo",
        ],
    },
}

# Mail. Without EMAIL_HOST nothing leaves the server: messages go to the
# container log (console backend), which is how the site ran on Render.
# With EMAIL_HOST set (e.g. smtp.gmail.com + an app password) the SMTP
# backend is used unless EMAIL_BACKEND says otherwise.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1"
EMAIL_TIMEOUT = 30
EMAIL_BACKEND = os.environ.get(
    "EMAIL_BACKEND",
    "django.core.mail.backends.smtp.EmailBackend" if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend",
)
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "noreply@annunciationjax.org")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Where the office's notifications go (new requests, notes, sign-ups...).
# Blank → SiteSettings.email.
OFFICE_EMAIL = os.environ.get("OFFICE_EMAIL", "")
# The site's own address, for links in emails and absolute URLs.
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")

# ── commemorations ──────────────────────────────────────────────────────────
# Online offerings with the notes (commemorations/offerings.py) use the Square
# settings of the payments area — SQUARE_APPLICATION_ID, SQUARE_LOCATION_ID,
# SQUARE_ENVIRONMENT, DONATION_MIN_AMOUNT — read with getattr, so the notes
# page works (without the payment block) before or without them.
# `process_commemoration_notes --print` sends the batch PDF to a CUPS queue:
COMMEMORATION_PRINT_COMMAND = os.environ.get("COMMEMORATION_PRINT_COMMAND", "lp")
COMMEMORATION_PRINTER_NAME = os.environ.get("COMMEMORATION_PRINTER_NAME", "")


# ── content ──────────────────────────────────────────────────────────────────
# News, events, the photo gallery and the videos section (apps news, events,
# gallery). Both services are optional and switched on by their keys:
# - ImageKit.io: gallery photos, album covers and video posters go to its CDN
#   (gallery/storage.py). Blank → they are stored in MEDIA_ROOT as usual.
# - Bunny Stream: a video *file* uploaded in the admin is sent there and
#   transcoded (gallery/bunny_stream.py). Blank → the file is stored and served
#   as-is; YouTube/Vimeo links work either way.
IMAGEKIT_PRIVATE_KEY = os.environ.get("IMAGEKIT_PRIVATE_KEY", "")
IMAGEKIT_PUBLIC_KEY = os.environ.get("IMAGEKIT_PUBLIC_KEY", "")
IMAGEKIT_URL_ENDPOINT = os.environ.get("IMAGEKIT_URL_ENDPOINT", "")
IMAGEKIT_UPLOAD_FOLDER = os.environ.get("IMAGEKIT_UPLOAD_FOLDER", "/annunciation")
BUNNY_STREAM_LIBRARY_ID = os.environ.get("BUNNY_STREAM_LIBRARY_ID", "")
BUNNY_STREAM_API_KEY = os.environ.get("BUNNY_STREAM_API_KEY", "")
BUNNY_STREAM_CDN_HOSTNAME = os.environ.get("BUNNY_STREAM_CDN_HOSTNAME", "")

# ── blog ──────────────────────────────────────────────────────────────────────
# Blog publish API (POST /blog/api/publish/) and newsletter campaign API
# (/newsletter/api/campaigns/). Each keeps only the SHA-256 of its bearer
# token, never the token itself; blank switches that endpoint off. The
# campaign API has its own token because it can e-mail every subscriber.
BLOG_PUBLISH_TOKEN_SHA256 = os.environ.get("BLOG_PUBLISH_TOKEN_SHA256", "").strip().lower()
BLOG_PUBLISH_MAX_IMAGE_BYTES = int(os.environ.get("BLOG_PUBLISH_MAX_IMAGE_BYTES", 8 * 1024 * 1024))
NEWSLETTER_API_TOKEN_SHA256 = os.environ.get("NEWSLETTER_API_TOKEN_SHA256", "").strip().lower()
NEWSLETTER_API_MAX_IMAGE_BYTES = int(os.environ.get("NEWSLETTER_API_MAX_IMAGE_BYTES", 8 * 1024 * 1024))
# Drafting campaigns with Claude in the admin. Blank key → the page says so
# and the button is disabled.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")

# ── admin ──
# The visit counter (visits/middleware.py): one anonymous row per public page
# a browser is shown, read on the admin's first page. VISITS_ENABLED=0 turns
# the counting off; rows older than VISITS_KEEP_DAYS are pruned once a day.
VISITS_ENABLED = os.environ.get("VISITS_ENABLED", "1") == "1"
VISITS_KEEP_DAYS = int(os.environ.get("VISITS_KEEP_DAYS", "400"))

# ── ministries ──
# After signing in, people land on their portal page (the day, their tasks,
# their ministries) rather than on the list of every ministry.
LOGIN_REDIRECT_URL = "ministries:dashboard"
# SHA-256 hex digest of the bearer token for the Coffee Hour API
# (/api/ministries/coffee-hour/). Blank turns the API off. Generate a token
# with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and
# store only its digest: `printf %s TOKEN | sha256sum`.
COFFEE_HOUR_API_TOKEN_SHA256 = os.environ.get("COFFEE_HOUR_API_TOKEN_SHA256", "").strip().lower()

# ── council ──
# Parish council portal: meeting recordings, AI drafts, amanu, the documents
# API and the ChMeetings sync. Every outside service is optional: a blank key
# switches its feature off (or hands over to the next engine in the ladder).

# Meeting recordings → transcript. Tried in this order, each only when its key
# is set: AssemblyAI (speakers separated, Russian), Modulate Velma, OpenAI
# Whisper. Languages are *expected*, never pinned.
ASSEMBLYAI_API_KEY = os.environ.get("ASSEMBLYAI_API_KEY", "")
ASSEMBLYAI_LANGUAGES = os.environ.get("ASSEMBLYAI_LANGUAGES", "ru,en")
ASSEMBLYAI_SPEECH_MODEL = os.environ.get("ASSEMBLYAI_SPEECH_MODEL", "")  # blank = AssemblyAI default
MODULATE_API_KEY = os.environ.get("MODULATE_API_KEY", "")
MODULATE_API_BASE = os.environ.get("MODULATE_API_BASE", "https://modulate-developer-apis.com/api")
MODULATE_TRANSCRIBE_PATH = os.environ.get("MODULATE_TRANSCRIBE_PATH", "velma-2-stt-batch")
MODULATE_SPEAKER_DIARIZATION = os.environ.get("MODULATE_SPEAKER_DIARIZATION", "1") == "1"
# OpenAI: Whisper (last rung of the ladder) and the minutes drafter.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_TRANSCRIBE_MODEL = os.environ.get("OPENAI_TRANSCRIBE_MODEL", "whisper-1")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
# Language the AI drafts protocols in ("ru" or "en").
COUNCIL_MINUTES_LANGUAGE = os.environ.get("COUNCIL_MINUTES_LANGUAGE", "ru")
# Anthropic (writing and improving mailings, sermon ideas) uses
# ANTHROPIC_API_KEY and ANTHROPIC_MODEL from the blog block above.
# amanu (meetings recorded on a Mac) posts finished sessions to
# /council/amanu/ingest/ with this token. Blank = endpoint switched off (503).
AMANU_INGEST_TOKEN = os.environ.get("AMANU_INGEST_TOKEN", "")
# Documents API (/council/api/documents/…) for the parish assistant. Only the
# SHA-256 of the bearer token lives here. Blank = endpoints switched off.
DOCUMENTS_API_TOKEN_SHA256 = os.environ.get("DOCUMENTS_API_TOKEN_SHA256", "").strip().lower()
DOCUMENTS_API_MAX_UPLOAD_BYTES = int(os.environ.get("DOCUMENTS_API_MAX_UPLOAD_BYTES", str(20 * 1024 * 1024)))
# ChMeetings People sync (manage.py sync_chmeetings, admin button).
CHMEETINGS_API_KEY = os.environ.get("CHMEETINGS_API_KEY", "")
CHMEETINGS_API_BASE = os.environ.get("CHMEETINGS_API_BASE", "https://api.chmeetings.com/api/v1")
CHMEETINGS_PAGE_SIZE = int(os.environ.get("CHMEETINGS_PAGE_SIZE", "200"))
# Sunday readings on the portal dashboard (orthocal.info). Blank = card
# shows only the services from the schedule.
COUNCIL_READINGS_API = os.environ.get("COUNCIL_READINGS_API", "https://orthocal.info/api/gregorian")

# ── payments ── online giving through Square (donations, recurring gifts,
# pledges) and the parish store. Without the SQUARE_* keys the card forms are
# hidden and the donation page stays as it is (Realm links, DonationMethod).
INSTALLED_APPS += ["payments", "shop"]

# Square: https://developer.squareup.com/apps . The Application ID and the
# Location ID are public (sent to the browser); the Access Token is secret.
SQUARE_APPLICATION_ID = os.environ.get("SQUARE_APPLICATION_ID", "")
SQUARE_LOCATION_ID = os.environ.get("SQUARE_LOCATION_ID", "")
SQUARE_ACCESS_TOKEN = os.environ.get("SQUARE_ACCESS_TOKEN", "")
SQUARE_ENVIRONMENT = os.environ.get("SQUARE_ENVIRONMENT", "production")  # or "sandbox"
# Recurring gifts (Square Subscriptions): `manage.py setup_square_subscriptions`
# creates the plan once and prints these three ids. Blank hides that option.
SQUARE_PLAN_VARIATION_WEEKLY = os.environ.get("SQUARE_PLAN_VARIATION_WEEKLY", "")
SQUARE_PLAN_VARIATION_MONTHLY = os.environ.get("SQUARE_PLAN_VARIATION_MONTHLY", "")
SQUARE_PLAN_VARIATION_ANNUAL = os.environ.get("SQUARE_PLAN_VARIATION_ANNUAL", "")
# Card-testing guard on every card form: the smallest amount a donor may
# choose (whole dollars; the fixed-price offerings keep their prices), and how
# many cards one address may try per rolling hour, accepted or declined.
DONATION_MIN_AMOUNT = int(os.environ.get("DONATION_MIN_AMOUNT", "5"))
PAYMENT_ATTEMPTS_PER_HOUR = int(os.environ.get("PAYMENT_ATTEMPTS_PER_HOUR", "3"))
# Apple Pay: the file Square offers when the domain is registered, served at
# /.well-known/apple-developer-merchantid-domain-association (404 until it exists).
APPLE_PAY_DOMAIN_ASSOCIATION_FILE = Path(
    os.environ.get("APPLE_PAY_DOMAIN_ASSOCIATION_FILE")
    or BASE_DIR / "payments" / "wellknown" / "apple-developer-merchantid-domain-association"
)
# Whose address a request is (payments/client_ip.py — also used by visits and
# the gallery's upload limit): the visitor's address header is trusted only
# when the peer is one of these networks — the cloudflared container on the
# private Docker network.
CLIENT_IP_HEADER = os.environ.get("CLIENT_IP_HEADER", "CF-Connecting-IP")
CLIENT_IP_TRUSTED_PROXIES = [
    cidr.strip() for cidr in os.environ.get(
        "CLIENT_IP_TRUSTED_PROXIES",
        "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,::1/128,fc00::/7",
    ).split(",") if cidr.strip()
]
# The pledges API (/payments/api/pledges/): SHA-256 of its bearer token.
# Blank switches the API off.
PLEDGES_API_TOKEN_SHA256 = os.environ.get("PLEDGES_API_TOKEN_SHA256", "")
# The parish store's optional AI helper (product name, address, description
# and SEO in the admin). Without its own key it uses the site's
# ANTHROPIC_API_KEY / ANTHROPIC_MODEL (the newsletter drafts), so one key
# serves both; no key at all and the buttons are not shown.
SHOP_ANTHROPIC_API_KEY = os.environ.get("SHOP_ANTHROPIC_API_KEY", "") or ANTHROPIC_API_KEY
SHOP_AI_MODEL = os.environ.get("SHOP_AI_MODEL", "") or ANTHROPIC_MODEL

# ── chat ── the parish chat bot (app `chat`) ──────────────────────────────────
# The floating chat on the public pages answers through Claude, with the
# ANTHROPIC_API_KEY of the blog block above; without it the chat is simply not
# shown. The office switches it off, adds facts and reads the conversations in
# the admin (Чат-помощник). CHAT_BOT_MODEL overrides ANTHROPIC_MODEL for the
# chat only.
CHAT_BOT_MODEL = os.environ.get("CHAT_BOT_MODEL", "") or ANTHROPIC_MODEL
# low | medium | high — how hard the model thinks before answering. A chat
# answer is short, so "low" keeps it quick and cheap; blank sends no effort.
CHAT_BOT_EFFORT = os.environ.get("CHAT_BOT_EFFORT", "low")
# orthocal.info's Julian feed gives the saints and readings of the day (best
# effort, cached). Blank switches it off; the calendar then comes from the
# parish schedule and the offline computation only.
CHAT_ORTHOCAL_URL = os.environ.get(
    "CHAT_ORTHOCAL_URL", "https://orthocal.info/api/julian/{year}/{month}/{day}/"
)
# The parish's patronal feast in church (old-style) dates: the Annunciation,
# 25 March, kept on 7 April of the civil calendar.
PARISH_PATRONAL_FEAST = (3, 25)
# ── chat ── the phone app's API (app `api`, /api/v1/) ─────────────────────────
# MOBILE_APP_KEY: when set, the API's writes (names for the Liturgy, treba
# requests, registering a phone) ask for it in the X-App-Key header. Reads stay
# public. EXPO_ACCESS_TOKEN: only if "enhanced push security" is on for the
# app's project at expo.dev; push notices go out through Expo either way.
MOBILE_APP_KEY = os.environ.get("MOBILE_APP_KEY", "")
EXPO_ACCESS_TOKEN = os.environ.get("EXPO_ACCESS_TOKEN", "")
