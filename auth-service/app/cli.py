"""User administration.

    docker compose run --rm auth-migrate python -m app.cli set-user alice \
        --scope "users:read products:read"
    docker compose run --rm auth-migrate python -m app.cli disable-user alice
"""

import argparse
import getpass
import os
import sys
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import RefreshToken, User, session_factory
from app.passwords import hash_password, verify_password
from app.service import normalize_username

MIN_PASSWORD_LENGTH = 12
DEMO_SCOPE = "users:read products:read"


def _revoke_sessions(session: Session, user: User) -> None:
    session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


def _find(session: Session, username: str) -> User | None:
    return session.scalar(select(User).where(User.username == username).with_for_update())


def set_user(session: Session, username: str, password: str, scope: str) -> None:
    """Create the user, or reset password, scope and lockout if it exists."""
    username = normalize_username(username)
    if not 1 <= len(username) <= 120:
        raise SystemExit("Username must be 1 to 120 characters.")
    if not MIN_PASSWORD_LENGTH <= len(password) <= 256:
        raise SystemExit(f"Password must be {MIN_PASSWORD_LENGTH} to 256 characters.")
    user = _find(session, username)
    if user is None:
        session.add(User(username=username, password_hash=hash_password(password), scope=scope))
        return
    if not verify_password(user.password_hash, password):
        user.password_hash = hash_password(password)
        _revoke_sessions(session, user)
    user.scope = scope
    user.is_active = True
    user.failed_logins = 0
    user.locked_until = None


def disable_user(session: Session, username: str) -> None:
    user = _find(session, normalize_username(username))
    if user is None:
        raise SystemExit("No such user.")
    user.is_active = False
    _revoke_sessions(session, user)


def read_password() -> str:
    # Not accepted as an argument: it would end up in shell history and
    # process listings.
    if sys.stdin.isatty():
        return getpass.getpass("Password: ")
    return sys.stdin.readline().rstrip("\r\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage gateway users")
    commands = parser.add_subparsers(dest="command", required=True)
    set_parser = commands.add_parser("set-user", help="create or update a user")
    set_parser.add_argument("username")
    set_parser.add_argument("--scope", default="", help="space-separated scopes")
    disable_parser = commands.add_parser("disable-user", help="block a user and end sessions")
    disable_parser.add_argument("username")
    commands.add_parser("seed-demo", help="sync the demo user from DEMO_USERNAME/DEMO_PASSWORD")
    args = parser.parse_args()

    if args.command == "seed-demo" and not os.getenv("DEMO_USERNAME"):
        print("DEMO_USERNAME is empty; no demo user seeded.")
        return

    with session_factory().begin() as session:
        if args.command == "set-user":
            set_user(session, args.username, read_password(), args.scope)
        elif args.command == "disable-user":
            disable_user(session, args.username)
        else:
            set_user(session, os.environ["DEMO_USERNAME"], os.environ["DEMO_PASSWORD"], DEMO_SCOPE)
    print("Done.")


if __name__ == "__main__":
    main()
