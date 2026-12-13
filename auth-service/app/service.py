"""Login, refresh-token rotation and logout."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from prometheus_client import Counter
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.db import AuthEvent, RefreshToken, User
from app.passwords import verify_password
from gateway_common.security import ALGORITHM

AUTH_EVENTS = Counter("auth_events_total", "Authentication events", ["event"])


@dataclass(frozen=True)
class RequestInfo:
    client_ip: str | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int


def normalize_username(username: str) -> str:
    return username.strip().lower()


def _digest(token: str) -> str:
    # Refresh tokens are 256-bit random values, so a fast hash is sufficient.
    return hashlib.sha256(token.encode()).hexdigest()


class AuthService:
    """Login and refresh return None on rejection; the reason is only audited."""

    def __init__(self, sessions: sessionmaker[Session], settings: Settings):
        self._sessions = sessions
        self._settings = settings

    def login(self, username: str, password: str, info: RequestInfo) -> TokenPair | None:
        username = normalize_username(username)
        with self._sessions() as session:
            user = session.scalar(select(User).where(User.username == username))

        # Always hash, whatever the account state, to keep timing uniform. No
        # database connection is held meanwhile.
        password_ok = verify_password(user.password_hash if user else None, password)
        now = datetime.now(UTC)

        with self._sessions.begin() as session:
            if user is None:
                self._audit(session, username, "login_failed", info)
                return None
            # Re-read under lock: a concurrent attempt may have locked the account.
            user = session.get_one(User, user.id, with_for_update=True)
            if not user.is_active:
                self._audit(session, username, "login_inactive", info)
                return None
            if user.locked_until and user.locked_until > now:
                self._audit(session, username, "login_locked", info)
                return None
            if not password_ok:
                self._record_failure(session, user, now, info)
                return None

            user.failed_logins = 0
            user.locked_until = None
            session.execute(
                delete(RefreshToken).where(
                    RefreshToken.user_id == user.id, RefreshToken.expires_at < now
                )
            )
            self._audit(session, username, "login_success", info)
            expires_at = now + timedelta(hours=self._settings.refresh_token_hours)
            return self._issue(session, user, uuid.uuid4(), expires_at, now)

    def refresh(self, token: str, info: RequestInfo) -> TokenPair | None:
        now = datetime.now(UTC)
        with self._sessions.begin() as session:
            found = self._find_locked(session, token)
            if found is None:
                return None
            row, user = found
            if row.used_at or row.revoked_at:
                # A spent token came back: either the client or a thief holds a
                # stale copy. Both lose the session.
                self._revoke_family(session, row.family_id, now)
                self._audit(session, user.username, "refresh_reuse_detected", info)
                return None
            if row.expires_at <= now or not user.is_active:
                self._audit(session, user.username, "refresh_rejected", info)
                return None
            row.used_at = now
            self._audit(session, user.username, "refresh_success", info)
            # The session keeps its original deadline; refreshing never extends it.
            return self._issue(session, user, row.family_id, row.expires_at, now)

    def logout(self, token: str, info: RequestInfo) -> None:
        with self._sessions.begin() as session:
            found = self._find_locked(session, token)
            if found is None:
                return
            row, user = found
            self._revoke_family(session, row.family_id, datetime.now(UTC))
            self._audit(session, user.username, "logout", info)

    @staticmethod
    def _find_locked(session: Session, token: str) -> tuple[RefreshToken, User] | None:
        row = session.scalar(select(RefreshToken).where(RefreshToken.token_hash == _digest(token)))
        if row is None:
            return None
        # Locking the user serializes all token operations for that account, so
        # revocation cannot miss a token being issued concurrently.
        user = session.get_one(User, row.user_id, with_for_update=True)
        session.refresh(row)
        return row, user

    @staticmethod
    def _revoke_family(session: Session, family_id: uuid.UUID, now: datetime) -> None:
        session.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )

    def _record_failure(
        self, session: Session, user: User, now: datetime, info: RequestInfo
    ) -> None:
        user.failed_logins += 1
        event = "login_failed"
        if user.failed_logins >= self._settings.max_failed_logins:
            user.failed_logins = 0
            user.locked_until = now + timedelta(minutes=self._settings.lockout_minutes)
            event = "account_locked"
        self._audit(session, user.username, event, info)

    def _issue(
        self,
        session: Session,
        user: User,
        family_id: uuid.UUID,
        refresh_expires_at: datetime,
        now: datetime,
    ) -> TokenPair:
        lifetime = timedelta(minutes=self._settings.access_token_minutes)
        claims = {
            "iss": self._settings.jwt_issuer,
            "aud": self._settings.jwt_audience,
            "sub": user.username,
            "iat": now,
            "exp": now + lifetime,
            "jti": str(uuid.uuid4()),
            "scope": user.scope,
        }
        access_token = jwt.encode(
            claims,
            self._settings.jwt_private_key,
            algorithm=ALGORITHM,
            headers={"kid": self._settings.jwt_active_kid},
        )
        refresh_token = secrets.token_urlsafe(32)
        session.add(
            RefreshToken(
                user_id=user.id,
                family_id=family_id,
                token_hash=_digest(refresh_token),
                expires_at=refresh_expires_at,
            )
        )
        return TokenPair(access_token, refresh_token, int(lifetime.total_seconds()))

    @staticmethod
    def _audit(session: Session, username: str, event: str, info: RequestInfo) -> None:
        AUTH_EVENTS.labels(event).inc()
        session.add(
            AuthEvent(
                username=username[:120],
                event_type=event,
                client_ip=info.client_ip,
                request_id=info.request_id,
            )
        )
