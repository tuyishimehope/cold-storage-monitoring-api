"""Command line tasks.

Create the first admin (admins then add clients, rooms and sensors via the API):
    python -m app.cli create-admin admin@example.com
The password is asked for, so it doesn't end up in the shell history.

Archive a month of readings to a checksummed file and detach it from the
live table (no reading is changed or deleted):
    python -m app.cli archive-month 2026-01 [--out archives/]

Create the reading partitions for this month and the next two (the checker
also does this every hour):
    python -m app.cli ensure-partitions
"""

import argparse
import asyncio
import getpass
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import select

from app.config.settings import settings
from app.db.engine import SessionLocal, async_engine
from app.models.model import Role, UserAccount
from app.service.auth.service import hash_password, normalize_email
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError
from app.service.retention.service import archive_month, ensure_partitions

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


async def run_archive(month: date, out_dir: Path) -> None:
    try:
        async with SessionLocal() as session:
            archive = await archive_month(
                session, month, out_dir, actor=None, now=datetime.now(UTC)
            )
    except (ConflictError, InvalidRequestError, NotFoundError) as e:
        sys.exit(str(e))
    finally:
        await async_engine.dispose()
    print(
        f"Archived {month:%Y-%m}: {archive.row_count} readings to "
        f"{archive.file_path} (sha256 {archive.sha256}); the rows are kept in "
        f"table {archive.detached_table}"
    )


async def run_ensure_partitions() -> None:
    async with SessionLocal() as session:
        created = await ensure_partitions(session, datetime.now(UTC))
    await async_engine.dispose()
    print("Created: " + ", ".join(created) if created else "All partitions exist")


def _month(value: str) -> date:
    try:
        return datetime.strptime(value, "%Y-%m").date()
    except ValueError as e:
        raise argparse.ArgumentTypeError("use YYYY-MM, e.g. 2026-01") from e


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="create an admin login")
    admin.add_argument("email")
    archive = commands.add_parser(
        "archive-month", help="export a past month and detach its partition"
    )
    archive.add_argument("month", type=_month, help="YYYY-MM")
    archive.add_argument("--out", type=Path, default=Path(settings.ARCHIVE_DIR))
    commands.add_parser("ensure-partitions", help="create upcoming partitions")
    args = parser.parse_args()

    if args.command == "create-admin":
        password = getpass.getpass("Password: ")
        if len(password) < MIN_PASSWORD_LENGTH:
            sys.exit(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        if password != getpass.getpass("Repeat password: "):
            sys.exit("Passwords don't match")
        asyncio.run(create_admin(args.email, password))
    elif args.command == "archive-month":
        asyncio.run(run_archive(args.month, args.out))
    elif args.command == "ensure-partitions":
        asyncio.run(run_ensure_partitions())


if __name__ == "__main__":
    main()
