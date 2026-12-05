"""Sending a notice to the phones, through Expo's push service.

Expo hands each message on to Apple (APNs) or Google (FCM), so the site needs
no Apple key and no Firebase project of its own. ``EXPO_ACCESS_TOKEN`` is
optional: set it only if "enhanced push security" is switched on for the
project at expo.dev. Tests never reach Expo: they replace :func:`_post`.
"""
import logging

import requests
from django.conf import settings
from django.utils import timezone

from .models import Device, PushMessage

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
BATCH = 100          # Expo's limit per request
TIMEOUT = 20


def _post(messages):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    token = getattr(settings, "EXPO_ACCESS_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    resp = requests.post(EXPO_PUSH_URL, json=messages, headers=headers, timeout=TIMEOUT)
    resp.raise_for_status()
    return resp.json().get("data") or []


def send(message: PushMessage):
    """Send one notice to every active phone that asked for its topic.

    Returns ``(sent, failed)`` and records both on the message. A phone Expo
    reports as no longer registered is switched off, so it is not tried again.
    """
    devices = list(Device.objects.filter(is_active=True, **{message.topic: True}))
    data = {"topic": message.topic}
    if message.announcement_id:
        data["announcement"] = message.announcement_id

    sent = failed = 0
    for start in range(0, len(devices), BATCH):
        chunk = devices[start:start + BATCH]
        payload = []
        for device in chunk:
            title, body = message.text_for(device.lang)
            payload.append({"to": device.token, "title": title, "body": body,
                            "sound": "default", "data": data})
        try:
            tickets = _post(payload)
        except Exception as exc:
            logger.warning("push: Expo refused a batch (%s)", exc)
            failed += len(chunk)
            continue

        for i, device in enumerate(chunk):
            ticket = tickets[i] if i < len(tickets) and isinstance(tickets[i], dict) else {}
            if ticket.get("status") == "ok":
                sent += 1
                continue
            failed += 1
            error = (ticket.get("details") or {}).get("error") or ticket.get("message") or "error"
            device.last_error = str(error)[:200]
            if error == "DeviceNotRegistered":
                device.is_active = False
            device.save(update_fields=["last_error", "is_active", "updated_at"])

    message.sent_at = timezone.now()
    message.sent_count = sent
    message.failed_count = failed
    message.save(update_fields=["sent_at", "sent_count", "failed_count"])
    return sent, failed
