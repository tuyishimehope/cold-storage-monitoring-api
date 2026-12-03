"""Command line tasks.

Create the first admin (admins then add clients, rooms and sensors via the API):
    python -m app.cli create-admin admin@example.com
The password is asked for, so it doesn't end up in the shell history.
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import select

from app.db.engine import SessionLocal, async_engine
from app.models.model import Role, UserAccount
from app.service.auth.service import hash_password, normalize_email

MIN_PASSWORD_LENGTH = 12


async def create_admin(email: str, password: str) -> None:
    email = normalize_email(email)
    async with SessionLocal() as session:
        if await session.scalar(select(UserAccount).where(UserAccount.email == email)):
            sys.exit(f"A login with email {email} already exists")
        session.add(
            UserAccount(
                email=email, password_hash=hash_password(password), role=Role.ADMIN
            )
        )
        await session.commit()
    await async_engine.dispose()
    print(f"Admin {email} created")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin login")
    admin.add_argument("email")
    args = parser.parse_args()

    if args.command == "create-admin":
        password = getpass.getpass("Password: ")
        if len(password) < MIN_PASSWORD_LENGTH:
            sys.exit(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        if password != getpass.getpass("Repeat password: "):
            sys.exit("Passwords don't match")
        asyncio.run(create_admin(args.email, password))


if __name__ == "__main__":
    main()
