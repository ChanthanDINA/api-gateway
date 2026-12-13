import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from fastapi.testclient import TestClient

from gateway_common.app import create_app
from gateway_common.security import TokenVerifier, get_verifier, require_scope


def make_key() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return private.decode(), public.decode()


PRIVATE, PUBLIC = make_key()
OTHER_PRIVATE, OTHER_PUBLIC = make_key()


def token(private=PRIVATE, kid="k1", drop=(), **overrides) -> str:
    now = int(time.time())
    claims = {
        "iss": "issuer",
        "aud": "audience",
        "sub": "alice",
        "iat": now,
        "exp": now + 60,
        "jti": "1",
        "scope": "things:read",
        **overrides,
    }
    claims = {name: value for name, value in claims.items() if name not in drop}
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


@pytest.fixture(scope="module")
def client():
    app = create_app("test-service")

    @app.get("/things/{thing_id}", dependencies=[Depends(require_scope("things:read"))])
    def thing(thing_id: str):
        return {"id": thing_id}

    @app.get("/broken")
    def broken():
        raise RuntimeError("boom")

    verifier = TokenVerifier({"k1": PUBLIC, "k2": OTHER_PUBLIC}, "issuer", "audience")
    app.dependency_overrides[get_verifier] = lambda: verifier
    return TestClient(app, raise_server_exceptions=False)


def get(client, value):
    return client.get("/things/7", headers={"Authorization": f"Bearer {value}"})


def test_valid_token_is_accepted(client):
    assert get(client, token()).status_code == 200


def test_every_published_key_is_accepted_during_rotation(client):
    assert get(client, token(private=OTHER_PRIVATE, kid="k2")).status_code == 200


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(token(exp=int(time.time()) - 1), id="expired"),
        pytest.param(token(iss="someone-else"), id="wrong issuer"),
        pytest.param(token(aud="another-api"), id="wrong audience"),
        pytest.param(token(drop=["exp"]), id="never expires"),
        pytest.param(token(kid="unknown"), id="unknown key"),
        pytest.param(token(private=OTHER_PRIVATE), id="signed by a different key"),
        pytest.param(jwt.encode({"sub": "alice"}, "", algorithm="none"), id="unsigned"),
        pytest.param("not-a-token", id="garbage"),
    ],
)
def test_invalid_token_is_rejected(client, bad):
    response = get(client, bad)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_missing_token_is_rejected(client):
    assert client.get("/things/7").status_code == 401


def test_missing_scope_is_forbidden(client):
    assert get(client, token(scope="things:readonly other")).status_code == 403


def test_request_id_is_propagated_only_when_safe(client):
    echoed = client.get("/health", headers={"X-Request-ID": "abc-123"})
    assert echoed.headers["X-Request-ID"] == "abc-123"
    replaced = client.get("/health", headers={"X-Request-ID": 'x" injected'})
    assert "injected" not in replaced.headers["X-Request-ID"]


def test_metrics_use_route_templates_and_count_crashes(client):
    get(client, token())
    client.get("/no/such/path")
    client.get("/broken")
    metrics = client.get("/metrics").text
    assert 'route="/things/{thing_id}",service="test-service",status="200"' in metrics
    assert 'route="/broken",service="test-service",status="500"' in metrics
    assert 'route="unmatched"' in metrics
    assert "/no/such/path" not in metrics
