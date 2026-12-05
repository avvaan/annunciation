"""Client for the ChMeetings Developer API — live People sync.

ChMeetings is where parishioners register; the site is where the mailings are
sent. Pulling People over the API keeps a single shared contact list.

    GET {CHMEETINGS_API_BASE}/people
    header:   ApiKey: <CHMEETINGS_API_KEY>
    response: {"data": [ {person…}, … ]}      (rate limit: 100 requests / 20s)

Requires a ChMeetings *Growth* plan and an API key generated under
Integrations → Developer API. Docs:
https://help.chmeetings.com/hc/en-us/articles/4407466673937-Developer-API-Guide

The exact JSON field names ChMeetings returns can vary slightly between
accounts, so the field mapping (see ``council.people_import``) matches on
normalised keys with aliases. Run ``manage.py sync_chmeetings --inspect`` to
print the real field names an account returns.
"""

import time

import requests
from django.conf import settings


class ChMeetingsError(Exception):
    """Raised for any problem talking to the ChMeetings API."""


# Keys we try, in order, to identify a person for de-duplication across pages.
_ID_KEYS = ('Id', 'id', 'PersonId', 'personId', 'person_id', 'Person Id', 'PersonID')


def _person_key(person):
    """A stable key for a raw person dict, used to stop runaway pagination."""
    for key in _ID_KEYS:
        value = person.get(key)
        if value not in (None, ''):
            return ('id', str(value))
    email = person.get('Email') or person.get('email') or ''
    if email:
        return ('email', str(email).lower())
    return ('obj', repr(sorted((str(k), str(v)) for k, v in person.items()))[:200])


class ChMeetingsClient:
    """Thin wrapper over the ChMeetings People endpoint."""

    def __init__(self, api_key=None, base=None, page_size=None, timeout=30, session=None):
        self.api_key = (api_key if api_key is not None else getattr(settings, 'CHMEETINGS_API_KEY', '')) or ''
        self.base = (base if base is not None else getattr(settings, 'CHMEETINGS_API_BASE', '')) or ''
        self.base = self.base.rstrip('/')
        self.page_size = page_size or getattr(settings, 'CHMEETINGS_PAGE_SIZE', 200) or 200
        self.timeout = timeout
        self.session = session or requests.Session()

    @property
    def configured(self):
        return bool(self.api_key and self.base)

    def _headers(self):
        # ChMeetings authenticates with an "ApiKey" request header.
        return {'ApiKey': self.api_key, 'Accept': 'application/json'}

    def _get(self, path, params=None):
        if not self.configured:
            raise ChMeetingsError(
                'ChMeetings не настроен — задайте CHMEETINGS_API_KEY.'
            )
        url = f'{self.base}/{path.lstrip("/")}'
        for attempt in range(4):
            try:
                resp = self.session.get(
                    url, headers=self._headers(), params=params, timeout=self.timeout
                )
            except requests.RequestException as exc:
                raise ChMeetingsError(f'Could not reach ChMeetings: {exc}') from exc

            if resp.status_code == 429:
                # Rate limited (100 requests / 20s) — short backoff, then retry.
                time.sleep(3 * (attempt + 1))
                continue
            if resp.status_code in (401, 403):
                raise ChMeetingsError(
                    'ChMeetings rejected the API key (HTTP %s). Check CHMEETINGS_API_KEY '
                    'and that the plan includes Developer API access.' % resp.status_code
                )
            if resp.status_code >= 400:
                raise ChMeetingsError(
                    f'ChMeetings API error {resp.status_code}: {resp.text[:300]}'
                )
            try:
                return resp.json()
            except ValueError as exc:
                raise ChMeetingsError('ChMeetings returned a non-JSON response.') from exc

        raise ChMeetingsError('ChMeetings API keeps rate limiting (429) — try again shortly.')

    @staticmethod
    def _extract_list(payload):
        """Pull the list of people out of whatever envelope the API used."""
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            for key in ('data', 'items', 'results', 'people', 'records'):
                value = payload.get(key)
                if isinstance(value, list):
                    return value
                if isinstance(value, dict):
                    for inner in ('items', 'results', 'people', 'records', 'data'):
                        if isinstance(value.get(inner), list):
                            return value[inner]
        return []

    def sample(self):
        """Return the raw first-page payload (for --inspect / diagnostics)."""
        return self._get('people', params={'page': 1, 'pageSize': min(self.page_size, 5)})

    def fetch_people(self, max_pages=500):
        """Yield every person dict, following pagination defensively.

        Works whether the API paginates or ignores the paging params and
        returns everything at once: pages are de-duplicated by person key, and
        iteration stops as soon as a page adds nothing new (or returns fewer
        than a full page), so a non-paginating API can't loop forever.
        """
        seen = set()
        page = 1
        while page <= max_pages:
            payload = self._get('people', params={'page': page, 'pageSize': self.page_size})
            batch = self._extract_list(payload)
            if not batch:
                break
            new_in_page = 0
            for person in batch:
                if not isinstance(person, dict):
                    continue
                key = _person_key(person)
                if key in seen:
                    continue
                seen.add(key)
                new_in_page += 1
                yield person
            if new_in_page == 0 or len(batch) < self.page_size:
                break
            page += 1
