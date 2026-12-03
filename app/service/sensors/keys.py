"""Sensor API keys.

A key is 256 random bits, so a plain SHA-256 is enough to store it safely
(no salt or slow hash needed, unlike a password) and it is cheap to check on
every reading.
"""

import hashlib
import secrets

_PREFIX = "csk_"  # makes a leaked key easy to recognise (e.g. in a log scan)


def new_api_key() -> str:
    return _PREFIX + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()
