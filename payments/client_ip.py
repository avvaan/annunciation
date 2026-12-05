"""Who is on the other end of a request — as far as it can be trusted.

The one reading of the visitor's address for the whole site: the
card-testing guard on /donate/pay/ and the store's checkout, the visit
counter (``visits.middleware.client_ip``) and the gallery's upload limit
(``gallery.ratelimit.bucket``) all go through it::

    from payments.client_ip import client_ip, client_key

    ip = client_ip(request)          # ipaddress object, or None
    key, full = client_key(request)  # ("203.0.113.7", "203.0.113.7"),
                                     # ("2001:db8:1:2::/64", "2001:db8:1:2::5"),
                                     # or ("unknown", "")

**How the site is reached.** On the home server the chain is visitor →
Cloudflare → ``cloudflared`` (a sibling Docker container) → gunicorn. So
``REMOTE_ADDR`` is the private Docker address of the ``cloudflared``
container, and the visitor is in the ``CF-Connecting-IP`` header, which
Cloudflare sets at its edge (overwriting whatever the visitor sent).

**What is trusted, step by step:**

1. The **peer** is ``REMOTE_ADDR`` — whoever opened the TCP connection to
   gunicorn. Nothing a visitor writes can change it.
2. If the peer is one of ``CLIENT_IP_TRUSTED_PROXIES`` (by default the
   private and loopback ranges, i.e. the tunnel container), the visitor is
   the ``CLIENT_IP_HEADER`` header (default ``CF-Connecting-IP``). If that
   header is missing or is not one address, the visitor is **unknown** —
   never the proxy itself, which would put every visitor in one bucket
   without saying so.
3. Otherwise the request reached gunicorn directly, and the visitor *is* the
   peer: ``CF-Connecting-IP`` and ``X-Forwarded-For`` are ignored, since on
   that path both are whatever the sender typed.
4. ``X-Forwarded-For`` is never read. Cloudflare *appends* to it, so its
   first entry is written by the visitor — a card tester sending a fresh one
   on every request would never reach a limit.
5. For counting, an **IPv6** visitor is taken by their **/64** — the block
   one connection is normally given — so rotating addresses inside it does
   not buy a fresh allowance. Anything missing or unparseable goes to one
   shared bucket, ``unknown``, which therefore fails closed.

This replaces St Nina's PythonAnywhere logic (``X-Real-IP`` from PA's load
balancer, then Cloudflare's published ranges): here the only hop in front of
gunicorn is our own tunnel container, so "the peer is on the private Docker
network" is the test, and no list of Cloudflare ranges has to be kept up to
date.

**One caveat.** If a host port is ever published for the web container
(``docker-compose.override.yml``), a machine on the home LAN reaches gunicorn
from the Docker gateway — also a private address — and could write its own
``CF-Connecting-IP``. Narrow ``CLIENT_IP_TRUSTED_PROXIES`` to the compose
network's subnet if that matters.
"""
import ipaddress
from functools import lru_cache

from django.conf import settings

# The one bucket for every request whose visitor cannot be told.
UNKNOWN = "unknown"

# An IPv6 visitor is counted by this prefix, not by the full address.
IPV6_PREFIX = 64

# Private and loopback ranges: the Docker network the tunnel container is on,
# and local runs. Overridden by settings.CLIENT_IP_TRUSTED_PROXIES.
DEFAULT_TRUSTED_PROXIES = (
    "127.0.0.0/8",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "::1/128",
    "fc00::/7",
)

DEFAULT_HEADER = "CF-Connecting-IP"


def parse(value):
    """An address object, or None for anything that is not one address.

    An IPv4 address written the IPv6 way (``::ffff:203.0.113.7``) is read as
    the IPv4 address, and an IPv6 zone (``%eth0``) is dropped.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text or len(text) > 100:
        return None
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    if ip.version == 6:
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        ip = ipaddress.IPv6Address(int(ip))          # without any %zone
    return ip


@lru_cache(maxsize=8)
def _networks(cidrs):
    networks = []
    for cidr in cidrs:
        cidr = (cidr or "").strip()
        if not cidr:
            continue
        # A bad entry in the setting is a configuration error worth failing
        # loudly on — silently trusting nothing (or everything) is worse.
        networks.append(ipaddress.ip_network(cidr, strict=False))
    return tuple(networks)


def trusted_proxies():
    configured = getattr(settings, "CLIENT_IP_TRUSTED_PROXIES", None)
    if configured is None:
        configured = DEFAULT_TRUSTED_PROXIES
    return _networks(tuple(configured))


def is_trusted_proxy(ip):
    return ip is not None and any(
        ip in net for net in trusted_proxies() if net.version == ip.version
    )


def _header_meta_key():
    name = getattr(settings, "CLIENT_IP_HEADER", "") or DEFAULT_HEADER
    return "HTTP_" + name.strip().upper().replace("-", "_")


def peer_address(request):
    """Whoever opened the connection to gunicorn."""
    return parse(request.META.get("REMOTE_ADDR"))


def client_ip(request):
    """The visitor's address as far as it can be trusted, or None."""
    peer = peer_address(request)
    if peer is None:
        return None
    if is_trusted_proxy(peer):
        # Present but unparseable is *not* a reason to fall back to the peer:
        # that would let a sender choose between two readings. It is unknown.
        return parse(request.META.get(_header_meta_key()))
    return peer


def bucket(ip):
    """The key an address is counted under: the IPv4 address itself, an IPv6
    address's /64, or ``unknown``."""
    if ip is None:
        return UNKNOWN
    if ip.version == 6:
        keep = (1 << 128) - (1 << (128 - IPV6_PREFIX))
        return str(ipaddress.IPv6Network((int(ip) & keep, IPV6_PREFIX)))
    return str(ip)


def client_key(request):
    """(bucket the request is counted under, the visitor's full address or '')."""
    ip = client_ip(request)
    return bucket(ip), ("" if ip is None else str(ip))
