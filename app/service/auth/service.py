"""Passwords and login tokens."""

from datetime import datetime, timedelta

import jwt
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.model import UserAccount

_ALGORITHM = "HS256"
_password_hash = PasswordHash.recommended()  # argon2
# Checked when the email is unknown, so a wrong email takes as long as a wrong
# password (no timing hint about which emails exist).
_DUMMY_HASH = _password_hash.hash("dummy-password")


def hash_password(password: str) -> str:
    return _password_hash.hash(password)


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def authenticate(
    session: AsyncSession, email: str, password: str
) -> UserAccount | None:
    user = await session.scalar(
        select(UserAccount).where(UserAccount.email == normalize_email(email))
    )
    if user is None:
        _password_hash.verify(password, _DUMMY_HASH)
        return None
    if not _password_hash.verify(password, user.password_hash):
        return None
    if not user.is_active:
        return None
    return user


def create_access_token(user_id: int, now: datetime) -> str:
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=_ALGORITHM)


def user_id_from_token(token: str) -> int | None:
    """The user id in a valid, unexpired token; None for anything else."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[_ALGORITHM],
            options={"require": ["sub", "exp"]},
        )
        return int(payload["sub"])
    except (jwt.InvalidTokenError, ValueError):
        return None
