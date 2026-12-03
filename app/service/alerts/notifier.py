"""How alert messages leave the system."""

import logging
from typing import Protocol

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    async def send(self, contact: str, message: str) -> None:
        """Deliver the message, or raise. A raise means "try again later"."""
        ...


class LogNotifier:
    """Writes alerts to the log. Swap for an email/SMS sender in production."""

    async def send(self, contact: str, message: str) -> None:
        logger.warning("ALERT to %s: %s", contact, message)
