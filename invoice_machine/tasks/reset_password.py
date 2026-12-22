"""Set a new password for the login when the old one is lost.

Run it where the app runs, from a terminal:
    docker exec -it invoice-machine python -m invoice_machine.tasks.reset_password

Access to the server is the authorization, so it asks for no old password. The new
one is read from a prompt rather than an argument, which would end up in the shell
history and the process list.
"""

import asyncio
import getpass
import sys

from sqlalchemy import delete, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

import invoice_machine.database as db
from invoice_machine.api.auth import hash_password, validate_password_complexity
from invoice_machine.config import prepare_runtime
from invoice_machine.database import Session as DbSession
from invoice_machine.database import User


async def reset_password(session: AsyncSession, user: User, password: str) -> None:
    """Store the new password and end every session, including a thief's."""
    error = validate_password_complexity(password)
    if error:
        raise ValueError(error)
    user.password_hash = hash_password(password)
    await session.execute(delete(DbSession).where(DbSession.user_id == user.id))
    await session.commit()


async def _find_user(session: AsyncSession) -> User | None:
    """The app's one account, or None before setup."""
    try:
        return (await session.execute(select(User).order_by(User.id).limit(1))).scalar()
    except OperationalError:
        # A database with no tables yet.
        return None


async def _username() -> str | None:
    async with db.async_session_maker() as session:
        user = await _find_user(session)
    await db.close_db()
    return user.username if user else None


async def _apply(password: str) -> None:
    async with db.async_session_maker() as session:
        user = await _find_user(session)
        if user is None:
            raise ValueError("The account no longer exists.")
        await reset_password(session, user, password)
    await db.close_db()


def _prompt_password() -> str:
    """Ask until two entries match and meet the requirements."""
    while True:
        password = getpass.getpass("New password: ")
        error = validate_password_complexity(password)
        # The login form refuses anything longer.
        if len(password) > 128:
            error = "Password must be at most 128 characters"
        if error:
            print(error)
        elif getpass.getpass("Repeat it: ") != password:
            print("The passwords do not match.")
        else:
            return password


def main() -> int:
    """Prompt for and store a new password; returns the exit status."""
    prepare_runtime()
    username = asyncio.run(_username())
    if username is None:
        print("There is no account yet. Open the app in a browser to create one.")
        return 1
    print(f"Resetting the password for {username}.")
    # Outside the event loop, whose signal handling would swallow Ctrl-C here.
    try:
        password = _prompt_password()
    except (EOFError, KeyboardInterrupt):
        print("\nNothing was changed.")
        return 1
    asyncio.run(_apply(password))
    print("Password changed. Every session was signed out.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
