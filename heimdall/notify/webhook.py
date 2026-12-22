"""Notifications to humans: a chat webhook (Discord or Slack format)."""

import logging
from typing import Protocol

import httpx

from heimdall.core.webhooks import WebhookLog
from heimdall.tools.redact import redact

log = logging.getLogger("heimdall.notify")


class Notifier(Protocol):
    def send(self, title: str, text: str) -> None: ...


def _record(webhooks: WebhookLog | None, title: str, text: str, outcome: str) -> None:
    # An approval message carries the token that authorizes the action;
    # redaction takes it out before the message is stored.
    if webhooks is not None:
        detail = {"title": title, "text": redact(text)}
        webhooks.record("heimdall", "chat", "notification", outcome, detail)


class NullNotifier:
    def __init__(self, webhooks: WebhookLog | None = None) -> None:
        self._webhooks = webhooks

    def send(self, title: str, text: str) -> None:
        log.info("%s: %s", title, text)
        _record(self._webhooks, title, text, "not sent: no chat webhook configured")


class WebhookNotifier:
    """Posts to an incoming webhook. The payload carries both `content`
    (Discord) and `text` (Slack), so either service accepts it.

    The message is built by Heimdall from structured data. Text that came
    from workloads has already been redacted for secrets before it got here.
    """

    def __init__(self, client: httpx.Client, url: str, webhooks: WebhookLog | None = None) -> None:
        self._client = client
        self._url = url
        self._webhooks = webhooks

    def send(self, title: str, text: str) -> None:
        message = f"**{title}**\n{text}"[:1900]
        try:
            response = self._client.post(self._url, json={"content": message, "text": message})
        except httpx.HTTPError as e:
            # A chat outage must never stop incident handling.
            log.warning("could not deliver notification %r", title)
            # The type only: the message can contain the URL, which is a secret.
            outcome = f"failed: {type(e).__name__}"
        else:
            outcome = "delivered" if response.is_success else f"failed: HTTP {response.status_code}"
        _record(self._webhooks, title, text, outcome)
