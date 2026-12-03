from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm

from app.db.dependency import SessionDep
from app.schemas.auth import Token
from app.service.auth.service import authenticate, create_access_token

AUTH_ROUTER = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@AUTH_ROUTER.post("/token")
async def login(
    form: Annotated[OAuth2PasswordRequestForm, Depends()], session: SessionDep
) -> Token:
    """Log in with email (as `username`) and password; returns a bearer token."""
    user = await authenticate(session, form.username, form.password)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Wrong email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Token(access_token=create_access_token(user.id, datetime.now(UTC)))
