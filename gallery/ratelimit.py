"""A small per-address allowance for the public photo upload.

The honeypot and the signed timestamp stop a careless bot; this stops a
careful one (or a stuck browser) from filling the moderation queue. Counted
in Django's cache — per process with the default local-memory cache, so with
two gunicorn workers the real allowance is up to twice the figure. That is a
soft limit by design: it costs nothing to run and needs no table.

On the home server every request reaches Django through the Cloudflare
tunnel, so REMOTE_ADDR is the tunnel container's private address and would
put every visitor in one bucket. When the peer is a private or loopback
address (our own proxy) the visitor's address is read from Cloudflare's
CF-Connecting-IP; a request from a public peer is counted by that peer, so
nobody outside can choose their own bucket by sending the header. That
reading is payments.client_ip's — one implementation for the whole site.
"""
from django.core.cache import cache

from payments.client_ip import client_key

UPLOADS_PER_HOUR = 5
WINDOW_SECONDS = 60 * 60


def bucket(request):
    """The visitor's address (an IPv6 one by its /64), or "unknown" — the
    site's one reading of it, payments.client_ip."""
    return client_key(request)[0]


def _key(request):
    return f"gallery-upload:{bucket(request)}"


def is_limited(request, limit=UPLOADS_PER_HOUR):
    return cache.get(_key(request), 0) >= limit


def record(request):
    key = _key(request)
    if not cache.add(key, 1, WINDOW_SECONDS):
        try:
            cache.incr(key)
        except ValueError:          # expired between add() and incr()
            cache.set(key, 1, WINDOW_SECONDS)
