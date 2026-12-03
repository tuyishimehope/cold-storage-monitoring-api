"""Who is calling: the logged-in user, and role checks."""

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

from app.db.dependency import SessionDep
from app.models.model import Role, UserAccount
from app.service.auth.service import user_id_from_token

_oauth2 = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/token")


async def get_current_user(
    token: Annotated[str, Depends(_oauth2)], session: SessionDep
) -> UserAccount:
    user_id = user_id_from_token(token)
    user = await session.get(UserAccount, user_id) if user_id is not None else None
    # Checked on every request, so switching a login off takes effect at once.
    if user is None or not user.is_active:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[UserAccount, Depends(get_current_user)]


async def require_admin(user: CurrentUser) -> UserAccount:
    if user.role != Role.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only")
    return user


async def require_client(user: CurrentUser) -> UserAccount:
    if user.role != Role.CLIENT or user.client_id is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Clients only")
    return user


async def require_client_manager(user: CurrentUser) -> UserAccount:
    user = await require_client(user)
    if not user.can_manage_users:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only your organisation's user managers"
        )
    return user


AdminUser = Annotated[UserAccount, Depends(require_admin)]
ClientUser = Annotated[UserAccount, Depends(require_client)]
ClientManager = Annotated[UserAccount, Depends(require_client_manager)]
