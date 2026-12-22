"""The command that sets a new password when the old one is lost."""

import pytest
from sqlalchemy import select

from invoice_machine.api.auth import create_session, hash_password, verify_password
from invoice_machine.database import Session, User
from invoice_machine.tasks import reset_password as task

NEW_PASSWORD = "N3w-passphrase"


@pytest.fixture
async def user(db_session):
    user = User(username="demo", password_hash=hash_password("Old-passw0rd"))
    db_session.add(user)
    await db_session.commit()
    await create_session(db_session, user.id)
    return user


@pytest.mark.asyncio
async def test_new_password_works_and_every_session_ends(db_session, user):
    await task.reset_password(db_session, user, NEW_PASSWORD)

    await db_session.refresh(user)
    assert verify_password(NEW_PASSWORD, user.password_hash)
    assert (await db_session.execute(select(Session))).scalars().all() == []


@pytest.mark.asyncio
async def test_weak_password_changes_nothing(db_session, user):
    before = user.password_hash
    with pytest.raises(ValueError):
        await task.reset_password(db_session, user, "short")
    assert user.password_hash == before


def test_prompt_repeats_until_the_entries_match(monkeypatch, capsys):
    answers = iter(["short", NEW_PASSWORD, "typo", NEW_PASSWORD, NEW_PASSWORD])
    monkeypatch.setattr(task.getpass, "getpass", lambda prompt: next(answers))

    assert task._prompt_password() == NEW_PASSWORD
    assert "do not match" in capsys.readouterr().out


def test_without_an_account_it_says_so(monkeypatch, capsys):
    async def nobody():
        return None

    monkeypatch.setattr(task, "prepare_runtime", lambda: None)
    monkeypatch.setattr(task, "_username", nobody)

    assert task.main() == 1
    assert "no account yet" in capsys.readouterr().out
