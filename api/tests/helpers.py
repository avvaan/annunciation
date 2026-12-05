# -*- coding: utf-8 -*-
"""Shared plumbing for the API tests. Nothing here reaches the network: the
church-calendar feed is cut off (chat's OfflineTestCase) and Expo is always
replaced by a mock of ``api.push._post``."""
import json

from django.urls import reverse

from chat.tests.helpers import OfflineTestCase

TOKEN = "ExponentPushToken[abcdefghijklmnop1234]"


class ApiTestCase(OfflineTestCase):
    def get(self, name, *args, **params):
        return self.client.get(reverse(f"api:{name}", args=args), params)

    def post(self, name, data, method="post", lang=None, **headers):
        url = reverse(f"api:{name}") + (f"?lang={lang}" if lang else "")
        return getattr(self.client, method)(url, data=json.dumps(data),
                                            content_type="application/json", **headers)
