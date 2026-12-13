"""Auth flows against a real PostgreSQL, because they rely on row locking.

Set DB_HOST, DB_PORT, DB_NAME, DB_USER and DB_PASSWORD to a disposable database
whose name ends in _test: its contents are deleted.
"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

if not os.getenv("DB_NAME", "").endswith("_test"):
    pytest.skip("needs a disposable *_test database", allow_module_level=True)

SERVICE_DIR = Path(__file__).parents[1]
sys.path.insert(0, str(SERVICE_DIR))

from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from sqlalchemy import select, text, update  # noqa: E402

from app.cli import disable_user, set_user  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import AuthEvent, RefreshToken, User, session_factory  # noqa: E402
from app.service import AuthService, RequestInfo  # noqa: E402
from gateway_common.security import TokenVerifier  # noqa: E402

PASSWORD = "correct horse battery"
INFO = RequestInfo("192.0.2.1", "req-1")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SETTINGS = Settings(
    jwt_issuer="issuer",
    jwt_audience="audience",
    jwt_active_kid="k1",
    jwt_private_key=KEY.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode(),
    access_token_minutes=15,
    refresh_token_hours=12,
    max_failed_logins=3,
    lockout_minutes=15,
)


@pytest.fixture(scope="module")
def sessions():
    sessions = session_factory()
    with sessions.begin() as session:
        session.execute(text("DROP SCHEMA public CASCADE"))
        session.execute(text("CREATE SCHEMA public"))
        # The table as created by the first release, with history to preserve.
        session.execute(
            text(
                "CREATE TABLE auth_events (id BIGSERIAL PRIMARY KEY, "
                "username VARCHAR(120) NOT NULL, event_type VARCHAR(40) NOT NULL, "
                "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
            )
        )
        session.execute(
            text("INSERT INTO auth_events (username, event_type) VALUES ('old', 'legacy')")
        )
    alembic = Config(str(SERVICE_DIR / "alembic.ini"))
    command.upgrade(alembic, "head")
    command.check(alembic)  # models and migrations must agree
    with sessions() as session:
        assert session.scalar(select(AuthEvent.event_type)) == "legacy"
    return sessions


@pytest.fixture
def auth(sessions):
    with sessions.begin() as session:
        session.execute(text("TRUNCATE users, refresh_tokens, auth_events"))
        set_user(session, "Alice", PASSWORD, "users:read")
    return AuthService(sessions, SETTINGS)


def events(sessions):
    with sessions() as session:
        return list(session.scalars(select(AuthEvent.event_type).order_by(AuthEvent.id)))


def test_login_issues_a_token_other_services_accept(auth, sessions):
    tokens = auth.login(" ALICE ", PASSWORD, INFO)
    public = KEY.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    verifier = TokenVerifier({"k1": public.decode()}, "issuer", "audience")
    principal = verifier.verify(tokens.access_token)
    assert (principal.subject, principal.scopes) == ("alice", {"users:read"})
    with sessions() as session:
        event = session.scalar(select(AuthEvent))
        assert (event.event_type, event.client_ip, event.request_id) == (
            "login_success",
            "192.0.2.1",
            "req-1",
        )


def test_nothing_sensitive_is_stored_in_clear(auth, sessions):
    tokens = auth.login("alice", PASSWORD, INFO)
    with sessions() as session:
        assert session.scalar(select(User.password_hash)).startswith("$argon2id$")
        assert session.scalar(select(RefreshToken.token_hash)) != tokens.refresh_token


def test_wrong_password_and_unknown_user_are_rejected(auth):
    assert auth.login("alice", "wrong", INFO) is None
    assert auth.login("nobody", PASSWORD, INFO) is None


def test_account_locks_then_recovers(auth, sessions):
    for _ in range(3):
        assert auth.login("alice", "wrong", INFO) is None
    assert auth.login("alice", PASSWORD, INFO) is None
    assert events(sessions) == ["login_failed", "login_failed", "account_locked", "login_locked"]
    with sessions.begin() as session:
        session.execute(update(User).values(locked_until=datetime.now(UTC) - timedelta(seconds=1)))
    assert auth.login("alice", PASSWORD, INFO)


def test_concurrent_guesses_cannot_outrun_the_lockout(auth, sessions):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: auth.login("alice", "wrong", INFO), range(8)))
    recorded = events(sessions)
    assert recorded.count("login_failed") == 2
    assert recorded.count("account_locked") == 1
    assert recorded.count("login_locked") == 5


def test_refresh_rotates_without_extending_the_session(auth, sessions):
    first = auth.login("alice", PASSWORD, INFO)
    second = auth.refresh(first.refresh_token, INFO)
    assert second.refresh_token != first.refresh_token
    with sessions() as session:
        assert len(set(session.scalars(select(RefreshToken.expires_at)))) == 1


def test_replaying_a_spent_token_ends_that_session_only(auth, sessions):
    other_device = auth.login("alice", PASSWORD, INFO)
    first = auth.login("alice", PASSWORD, INFO)
    second = auth.refresh(first.refresh_token, INFO)
    assert auth.refresh(first.refresh_token, INFO) is None
    assert auth.refresh(second.refresh_token, INFO) is None
    assert "refresh_reuse_detected" in events(sessions)
    assert auth.refresh(other_device.refresh_token, INFO)


def test_concurrent_refresh_succeeds_at_most_once(auth):
    tokens = auth.login("alice", PASSWORD, INFO)
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(lambda _: auth.refresh(tokens.refresh_token, INFO), range(8)))
    issued = [result for result in results if result]
    assert len(issued) == 1
    assert auth.refresh(issued[0].refresh_token, INFO) is None


def test_expired_and_unknown_refresh_tokens_are_rejected(auth, sessions):
    tokens = auth.login("alice", PASSWORD, INFO)
    with sessions.begin() as session:
        session.execute(update(RefreshToken).values(expires_at=datetime.now(UTC)))
    assert auth.refresh(tokens.refresh_token, INFO) is None
    assert auth.refresh("unknown", INFO) is None


def test_logout_ends_the_session(auth):
    tokens = auth.login("alice", PASSWORD, INFO)
    auth.logout(tokens.refresh_token, INFO)
    auth.logout("unknown", INFO)
    assert auth.refresh(tokens.refresh_token, INFO) is None


def test_password_change_and_disable_end_sessions(auth, sessions):
    tokens = auth.login("alice", PASSWORD, INFO)
    with sessions.begin() as session:
        set_user(session, "alice", "a different password", "users:read")
    assert auth.refresh(tokens.refresh_token, INFO) is None
    assert auth.login("alice", PASSWORD, INFO) is None

    tokens = auth.login("alice", "a different password", INFO)
    with sessions.begin() as session:
        disable_user(session, "alice")
    assert auth.refresh(tokens.refresh_token, INFO) is None
    assert auth.login("alice", "a different password", INFO) is None
