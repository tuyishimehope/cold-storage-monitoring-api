"""How alert messages leave the system.

A contact's address says how to reach them:
  someone@example.com  -> email (SMTP)
  +250788123456        -> SMS (Twilio)
  https://hooks...     -> webhook (JSON POST, HMAC-signed)
A channel that isn't configured logs its messages instead, loudly, so a
development setup works without mail or SMS accounts.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from enum import StrEnum
from typing import Protocol

import httpx

from app.config.settings import Settings

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    async def send(self, contact: str, message: str) -> None:
        """Deliver the message, or raise. A raise means "try again later"."""
        ...


class Channel(StrEnum):
    EMAIL = "email"
    SMS = "sms"
    WEBHOOK = "webhook"


_PHONE = re.compile(r"^\+[1-9]\d{6,14}$")  # E.164
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def channel_for(address: str) -> Channel:
    """Which channel an address uses; ValueError if it is none of them."""
    if address.startswith("https://"):
        return Channel.WEBHOOK
    if _PHONE.match(address):
        return Channel.SMS
    if _EMAIL.match(address):
        return Channel.EMAIL
    raise ValueError(
        f"{address!r} is not an email, a +E.164 phone number, or an https:// URL"
    )


def _subject(message: str) -> str:
    first = message.split(". ", 1)[0]
    return first if len(first) <= 120 else first[:117] + "..."


class LogNotifier:
    """Writes messages to the log. Used for channels that aren't configured."""

    def __init__(self, reason: str = "") -> None:
        self.reason = reason

    async def send(self, contact: str, message: str) -> None:
        suffix = f" ({self.reason})" if self.reason else ""
        logger.warning("ALERT to %s%s: %s", contact, suffix, message)


class EmailSender:
    def __init__(self, settings: Settings) -> None:
        assert settings.SMTP_HOST
        self.host = settings.SMTP_HOST
        self.port = settings.SMTP_PORT
        self.username = settings.SMTP_USERNAME
        self.password = settings.SMTP_PASSWORD
        self.sender = settings.SMTP_FROM
        self.starttls = settings.SMTP_STARTTLS
        self.timeout = settings.NOTIFY_TIMEOUT_SECONDS

    def build(self, contact: str, message: str) -> EmailMessage:
        email = EmailMessage()
        email["From"] = self.sender
        email["To"] = contact
        email["Subject"] = f"[Cold storage] {_subject(message)}"
        email.set_content(message)
        return email

    def _send_blocking(self, email: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=self.timeout) as smtp:
            if self.starttls:
                smtp.starttls()
            if self.username and self.password:
                smtp.login(self.username, self.password)
            smtp.send_message(email)

    async def send(self, contact: str, message: str) -> None:
        # smtplib blocks; run it off the event loop.
        await asyncio.to_thread(self._send_blocking, self.build(contact, message))


class TwilioSmsSender:
    def __init__(
        self, settings: Settings, client: httpx.AsyncClient | None = None
    ) -> None:
        assert settings.TWILIO_ACCOUNT_SID and settings.TWILIO_AUTH_TOKEN
        assert settings.TWILIO_FROM
        self.sid = settings.TWILIO_ACCOUNT_SID
        self.token = settings.TWILIO_AUTH_TOKEN
        self.sender = settings.TWILIO_FROM
        self.timeout = settings.NOTIFY_TIMEOUT_SECONDS
        self.client = client

    async def send(self, contact: str, message: str) -> None:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json"
        data = {"To": contact, "From": self.sender, "Body": message[:1600]}
        async with _client(self.client, self.timeout) as client:
            response = await client.post(url, data=data, auth=(self.sid, self.token))
            response.raise_for_status()


class WebhookSender:
    def __init__(
        self, settings: Settings, client: httpx.AsyncClient | None = None
    ) -> None:
        self.secret = settings.WEBHOOK_SECRET
        self.timeout = settings.NOTIFY_TIMEOUT_SECONDS
        self.client = client

    def body(self, contact: str, message: str) -> bytes:
        payload = {
            "contact": contact,
            "message": message,
            "sent_at": datetime.now(UTC).isoformat(),
        }
        return json.dumps(payload).encode()

    def signature(self, body: bytes) -> str | None:
        if not self.secret:
            return None
        digest = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    async def send(self, contact: str, message: str) -> None:
        body = self.body(contact, message)
        headers = {"Content-Type": "application/json"}
        if signature := self.signature(body):
            headers["X-Signature"] = signature
        async with _client(self.client, self.timeout) as client:
            response = await client.post(contact, content=body, headers=headers)
            response.raise_for_status()


class _client:
    """Use the given client (tests), or a fresh one closed after the call."""

    def __init__(self, client: httpx.AsyncClient | None, timeout: float) -> None:
        self.given = client
        self.timeout = timeout
        self.own: httpx.AsyncClient | None = None

    async def __aenter__(self) -> httpx.AsyncClient:
        if self.given is not None:
            return self.given
        self.own = httpx.AsyncClient(timeout=self.timeout)
        return self.own

    async def __aexit__(self, *exc: object) -> None:
        if self.own is not None:
            await self.own.aclose()


class RoutingNotifier:
    """Sends each message through the channel its address calls for."""

    def __init__(self, senders: dict[Channel, Notifier]) -> None:
        self.senders = senders

    async def send(self, contact: str, message: str) -> None:
        await self.senders[channel_for(contact)].send(contact, message)


def build_notifier(settings: Settings) -> RoutingNotifier:
    senders: dict[Channel, Notifier] = {
        Channel.EMAIL: (
            EmailSender(settings)
            if settings.SMTP_HOST
            else LogNotifier("email not configured: set SMTP_HOST")
        ),
        Channel.SMS: (
            TwilioSmsSender(settings)
            if settings.TWILIO_ACCOUNT_SID
            and settings.TWILIO_AUTH_TOKEN
            and settings.TWILIO_FROM
            else LogNotifier("SMS not configured: set TWILIO_*")
        ),
        Channel.WEBHOOK: WebhookSender(settings),
    }
    for channel, sender in senders.items():
        if isinstance(sender, LogNotifier):
            logger.warning("%s alerts will only be logged (%s)", channel, sender.reason)
    return RoutingNotifier(senders)
