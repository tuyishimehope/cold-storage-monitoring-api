"""Notification channels: which channel an address means, and what each
channel sends."""

import hashlib
import hmac
import json
from urllib.parse import parse_qs

import httpx
import pytest

from app.config.settings import Settings
from app.service.alerts.notifier import (
    Channel,
    EmailSender,
    LogNotifier,
    RoutingNotifier,
    TwilioSmsSender,
    WebhookSender,
    build_notifier,
    channel_for,
)

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    ("address", "channel"),
    [
        ("ops@example.com", Channel.EMAIL),
        ("+250788123456", Channel.SMS),
        ("https://hooks.example.com/cold", Channel.WEBHOOK),
    ],
)
def test_channel_from_address(address: str, channel: Channel) -> None:
    assert channel_for(address) == channel


@pytest.mark.parametrize(
    "address",
    ["", "ops", "0788123456", "+12", "http://hooks.example.com/cold", "ftp://x"],
)
def test_unknown_address_is_rejected(address: str) -> None:
    with pytest.raises(ValueError):
        channel_for(address)


def _settings(**values: object) -> Settings:
    return Settings.model_validate(values)


def test_email_subject_is_the_first_sentence() -> None:
    sender = EmailSender(
        _settings(SMTP_HOST="smtp.example.com", SMTP_FROM="alerts@example.com")
    )
    email = sender.build(
        "ops@example.com", "Room 1 is too warm. 9.5 °C, safe range 2-8 °C."
    )

    assert email["To"] == "ops@example.com"
    assert email["From"] == "alerts@example.com"
    assert email["Subject"] == "[Cold storage] Room 1 is too warm"
    assert "9.5 °C" in email.get_content()


def _recording_client(
    seen: list[httpx.Request], status: int = 200
) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status)

    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


async def test_webhook_is_signed_with_the_secret() -> None:
    seen: list[httpx.Request] = []
    sender = WebhookSender(
        _settings(WEBHOOK_SECRET="s3cret"), client=_recording_client(seen)
    )

    await sender.send("https://hooks.example.com/cold", "Room 1 is too warm.")

    [request] = seen
    assert str(request.url) == "https://hooks.example.com/cold"
    body = request.content
    assert json.loads(body)["message"] == "Room 1 is too warm."
    expected = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert request.headers["X-Signature"] == f"sha256={expected}"


async def test_webhook_without_secret_is_unsigned() -> None:
    seen: list[httpx.Request] = []
    sender = WebhookSender(
        _settings(WEBHOOK_SECRET=None), client=_recording_client(seen)
    )

    await sender.send("https://hooks.example.com/cold", "hello")

    assert "X-Signature" not in seen[0].headers


async def test_webhook_error_is_raised_so_the_send_is_retried() -> None:
    sender = WebhookSender(_settings(), client=_recording_client([], status=500))
    with pytest.raises(httpx.HTTPStatusError):
        await sender.send("https://hooks.example.com/cold", "hello")


async def test_sms_goes_through_twilio() -> None:
    seen: list[httpx.Request] = []
    sender = TwilioSmsSender(
        _settings(
            TWILIO_ACCOUNT_SID="AC123",
            TWILIO_AUTH_TOKEN="token",
            TWILIO_FROM="+15550001111",
        ),
        client=_recording_client(seen, status=201),
    )

    await sender.send("+250788123456", "Room 1 is too warm.")

    [request] = seen
    assert request.url.path == "/2010-04-01/Accounts/AC123/Messages.json"
    form = parse_qs(request.content.decode())
    assert form == {
        "To": ["+250788123456"],
        "From": ["+15550001111"],
        "Body": ["Room 1 is too warm."],
    }
    assert request.headers["Authorization"].startswith("Basic ")


async def test_routing_picks_the_channel_by_address() -> None:
    sent: list[tuple[str, str]] = []

    class Recorder:
        def __init__(self, name: str) -> None:
            self.name = name

        async def send(self, contact: str, message: str) -> None:
            sent.append((self.name, contact))

    notifier = RoutingNotifier(
        {channel: Recorder(channel.value) for channel in Channel}
    )
    await notifier.send("ops@example.com", "m")
    await notifier.send("+250788123456", "m")
    await notifier.send("https://hooks.example.com/x", "m")

    assert sent == [
        (Channel.EMAIL.value, "ops@example.com"),
        (Channel.SMS.value, "+250788123456"),
        (Channel.WEBHOOK.value, "https://hooks.example.com/x"),
    ]


def test_unconfigured_channels_only_log() -> None:
    notifier = build_notifier(
        _settings(SMTP_HOST=None, TWILIO_ACCOUNT_SID=None, TWILIO_AUTH_TOKEN=None)
    )
    assert isinstance(notifier.senders[Channel.EMAIL], LogNotifier)
    assert isinstance(notifier.senders[Channel.SMS], LogNotifier)
    assert isinstance(notifier.senders[Channel.WEBHOOK], WebhookSender)


def test_configured_channels_send() -> None:
    notifier = build_notifier(
        _settings(
            SMTP_HOST="smtp.example.com",
            TWILIO_ACCOUNT_SID="AC123",
            TWILIO_AUTH_TOKEN="token",
            TWILIO_FROM="+15550001111",
        )
    )
    assert isinstance(notifier.senders[Channel.EMAIL], EmailSender)
    assert isinstance(notifier.senders[Channel.SMS], TwilioSmsSender)
