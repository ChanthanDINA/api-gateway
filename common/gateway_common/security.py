"""Access-token verification.

Kong already rejects bad tokens at the edge. Services verify again so that a
request reaching them by any other path gets no implicit trust, and because
audience, issuer and scope checks are not covered by Kong's jwt plugin.
"""

import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

ALGORITHM = "RS256"
REQUIRED_CLAIMS = ["iss", "sub", "aud", "iat", "exp", "jti"]

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    subject: str
    scopes: frozenset[str]


class TokenVerifier:
    def __init__(self, public_keys: dict[str, str], issuer: str, audience: str):
        if not public_keys:
            raise ValueError("At least one JWT public key is required")
        self._keys = public_keys
        self._issuer = issuer
        self._audience = audience

    @classmethod
    def from_directory(cls, directory: Path, issuer: str, audience: str) -> "TokenVerifier":
        """Load every <kid>.pem, so old and new keys both work during rotation."""
        keys = {path.stem: path.read_text("utf-8") for path in directory.glob("*.pem")}
        return cls(keys, issuer, audience)

    def verify(self, token: str) -> Principal:
        kid = jwt.get_unverified_header(token).get("kid")
        key = self._keys.get(kid)
        if key is None:
            raise jwt.InvalidTokenError("Unknown signing key")
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=self._issuer,
            audience=self._audience,
            options={"require": REQUIRED_CLAIMS},
        )
        return Principal(claims["sub"], frozenset(str(claims.get("scope", "")).split()))


@lru_cache
def get_verifier() -> TokenVerifier:
    return TokenVerifier.from_directory(
        Path(os.environ["JWT_PUBLIC_KEY_DIR"]),
        issuer=os.environ["JWT_ISSUER"],
        audience=os.environ["JWT_AUDIENCE"],
    )


def current_principal(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    verifier: Annotated[TokenVerifier, Depends(get_verifier)],
) -> Principal:
    try:
        if credentials is None:
            raise jwt.InvalidTokenError("Missing bearer token")
        return verifier.verify(credentials.credentials)
    except jwt.PyJWTError:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid or missing access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None


def require_scope(scope: str) -> Callable[..., Principal]:
    def dependency(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
        if scope not in principal.scopes:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"Scope '{scope}' is required",
                headers={"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope}"'},
            )
        return principal

    return dependency
