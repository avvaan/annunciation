"""Who is asking, and how often — the cost and abuse guard for the chat and the API.

**Where the visitor's address is.** The site runs behind a Cloudflare Tunnel:
``cloudflared`` connects to the web container from inside the Docker network,
so ``REMOTE_ADDR`` is always a private Docker address and the real visitor is
in Cloudflare's ``CF-Connecting-IP`` header. That header is trusted **only
when the peer itself is private or loopback** — i.e. the request really came
through the tunnel. A request that reaches the container any other way is
counted by its own address, and whatever headers it sends are ignored, so a
forged ``CF-Connecting-IP`` or ``X-Forwarded-For`` cannot buy a fresh
allowance. (St Nina learnt this the hard way: reading the first
``X-Forwarded-For`` entry let a script send a new one every time.)

IPv6 visitors are counted by their **/64**, which is what one household or
phone gets. A missing or unreadable address goes into one shared ``unknown``
bucket, which fails closed rather than open.

**The counter** lives in the cache under a hash of the address — the address
itself is never stored — in fixed windows that start with the first hit. That
is rough, but enough for a cost guard. Note that the default cache is per
process, so with several gunicorn workers each worker counts on its own.
"""
from __future__ import annotations

import hashlib
import ipaddress

from django.core.cache import cache

UNKNOWN = "unknown"


def _parse(raw):
    try:
        return ipaddress.ip_address((raw or "").strip())
    except ValueError:
        return None


def client_ip(request):
    """The visitor's address as a string, or '' when it cannot be told."""
    peer = _parse(request.META.get("REMOTE_ADDR"))
    if peer is None:
        return ""
    if peer.is_private or peer.is_loopback:
        forwarded = _parse(request.META.get("HTTP_CF_CONNECTING_IP"))
        if forwarded is not None:
            return str(forwarded)
    return str(peer)


def client_key(request):
    """What is counted: the address, its /64 for IPv6, or ``unknown``."""
    ip = _parse(client_ip(request))
    if ip is None:
        return UNKNOWN
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def hit(bucket, request, limit, window=3600):
    """Count one request; True when this one is over ``limit`` in the window."""
    if not limit:
        return False
    digest = hashlib.sha256(client_key(request).encode("utf-8")).hexdigest()[:32]
    key = f"rl:{bucket}:{digest}"
    cache.add(key, 0, window)
    try:
        count = cache.incr(key)
    except ValueError:  # expired between add() and incr()
        cache.set(key, 1, window)
        count = 1
    return count > limit
