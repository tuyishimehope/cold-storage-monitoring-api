from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.engine import SessionLocal


async def get_db_session() -> AsyncGenerator[AsyncSession]:
    """One session per request; closed automatically when the request ends."""
    async with SessionLocal() as session:
        yield session



SessionDep = Annotated[AsyncSession, Depends(get_db_session)]
