"""Health check of the web container: GET /healthz/ the way the tunnel sends it.

docker-compose.yml runs ``python deploy/healthcheck.py`` inside the container;
exit status 0 means healthy (HTTP 200), 1 means not.

The request carries the first host of ALLOWED_HOSTS and
``X-Forwarded-Proto: https``, like every request Cloudflare forwards. Without
them DJANGO_DEBUG=0 answers 400 (unknown host) or 301 (to HTTPS). Redirects
are not followed: a 301 here means the site would bounce visitors, which is a
failure, and following it would ask the public site instead of this container.
"""
import http.client
import os
import sys
import urllib.request

URL = 'http://127.0.0.1:8000/healthz/'


class RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # urllib then raises HTTPError for the 3xx answer


def site_host():
    hosts = [h.strip().lstrip('.') for h in os.environ.get('ALLOWED_HOSTS', '').split(',')]
    return next((h for h in hosts if h and h != '*'), 'localhost')


def main():
    opener = urllib.request.build_opener(RefuseRedirects, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        URL, headers={'Host': site_host(), 'X-Forwarded-Proto': 'https'},
    )
    try:
        with opener.open(request, timeout=5) as response:
            status = response.status
    except (OSError, http.client.HTTPException) as error:
        print(f'unhealthy: {URL}: {error}', file=sys.stderr)
        return 1
    if status != 200:
        print(f'unhealthy: {URL} answered {status}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
