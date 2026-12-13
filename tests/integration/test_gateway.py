"""End-to-end tests against a running stack: docker compose up -d --build --wait

Credentials are read from .env. The rate-limit test uses up the login allowance,
so it runs last and a second run within a minute waits for the window to reset.
"""

import json
import os
import socket
import ssl
import subprocess
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).parents[2]
ENV = dict(
    line.split("=", 1)
    for line in (ROOT / ".env").read_text("utf-8").splitlines()
    if "=" in line and not line.startswith("#")
)
HTTP = os.getenv("GATEWAY_HTTP_URL", "http://127.0.0.1:8000")
HTTPS = os.getenv("GATEWAY_HTTPS_URL", "https://localhost:8443")


@pytest.fixture(scope="module")
def client():
    context = ssl.create_default_context(cafile=str(ROOT / "secrets/tls/tls.crt"))
    with httpx.Client(base_url=HTTPS, verify=context, timeout=20) as client:
        yield client


def login(client, password=None, path="/api/v1/auth/login"):
    body = {"username": ENV["DEMO_USERNAME"], "password": password or ENV["DEMO_PASSWORD"]}
    response = client.post(path, json=body)
    if response.status_code == 429:  # left over from a previous run
        time.sleep(int(response.headers["Retry-After"]) + 1)
        response = client.post(path, json=body)
    return response


@pytest.fixture(scope="module")
def tokens(client):
    response = login(client)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


@pytest.fixture(scope="module")
def bearer(tokens):
    return {"Authorization": f"Bearer {tokens['access_token']}"}


def kong_access_log(request_id):
    for _ in range(10):
        output = subprocess.run(
            ["docker", "compose", "logs", "--no-log-prefix", "--since", "2m", "kong"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        ).stdout
        for line in output.splitlines():
            if line.startswith("{") and request_id in line:
                return line
        time.sleep(0.5)
    raise AssertionError(f"No access log entry for {request_id}")


def test_health_is_answered_by_the_gateway(client):
    assert client.get("/health").json() == {"status": "ok", "service": "api-gateway"}
    assert httpx.get(f"{HTTP}/health").status_code == 200


def test_index_lists_only_endpoints_that_exist(client):
    index = client.get("/").json()
    assert index["service"] == "api-gateway"
    for endpoint in index["endpoints"]:
        assert client.request(endpoint["method"], endpoint["path"]).status_code != 404, endpoint
    assert client.get("/no-such-path").status_code == 404


def test_plain_http_follows_enforce_https():
    expected = 426 if ENV["ENFORCE_HTTPS"] == "true" else 401
    assert httpx.get(f"{HTTP}/api/v1/users/me").status_code == expected


@pytest.mark.parametrize("prefix", ["/api/v1", "/api"])
def test_authenticated_routes(client, bearer, prefix):
    me = client.get(f"{prefix}/users/me", headers=bearer)
    assert me.json() == {
        "username": ENV["DEMO_USERNAME"],
        "scopes": ["products:read", "users:read"],
        "gateway_consumer": "gateway-users",
    }
    for path in ("users", "users/", "products", "products/"):
        assert client.get(f"{prefix}/{path}", headers=bearer).json()["count"] > 0


@pytest.mark.parametrize("path", ["/api/v1/users/me", "/api/v1/products", "/api/products"])
def test_protected_routes_reject_bad_credentials(client, tokens, path):
    header, payload, signature = tokens["access_token"].split(".")
    tampered = f"{header}.{payload}.{signature[:-8]}AAAAAAAA"
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": f"Bearer {tampered}"}).status_code == 401
    assert client.get(path, params={"jwt": tokens["access_token"]}).status_code == 401
    assert client.get(path, headers={"apikey": ENV["PARTNER_API_KEY"]}).status_code == 401


@pytest.mark.parametrize("path", ["/partner/v1/catalog", "/partner/catalog"])
def test_partner_route_requires_an_api_key_header(client, bearer, path):
    key = ENV["PARTNER_API_KEY"]
    response = client.get(path, headers={"apikey": key})
    assert response.json()["channel"] == "partner-api"
    assert response.headers["RateLimit-Limit"] == ENV["PARTNER_RATE_LIMIT_PER_MINUTE"]
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"apikey": "wrong"}).status_code == 401
    assert client.get(path, params={"apikey": key}).status_code == 401
    assert client.get(path, headers=bearer).status_code == 401


@pytest.mark.parametrize("service", ["auth", "users", "products"])
@pytest.mark.parametrize("path", ["metrics", "health", "docs", "openapi.json"])
def test_internal_endpoints_are_not_exposed(client, bearer, service, path):
    response = client.get(f"/api/v1/{service}/{path}", headers=bearer)
    assert response.status_code == 404


def test_path_traversal_cannot_reach_internal_endpoints():
    # A raw socket, because HTTP clients normalize these paths before sending.
    for path in ("/api/auth/../metrics", "/api/auth/%2e%2e/metrics", "/api/auth/..%2fmetrics"):
        with socket.create_connection(("127.0.0.1", 8000), timeout=10) as connection:
            request = f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            connection.sendall(request.encode())
            status = connection.recv(64).split()[1]
        assert status in (b"400", b"404"), path


def test_refresh_rotation_and_logout(client):
    first = login(client).json()
    body = {"refresh_token": first["refresh_token"]}
    second = client.post("/api/v1/auth/refresh", json=body)
    assert second.status_code == 200
    latest = {"refresh_token": second.json()["refresh_token"]}
    assert client.post("/api/v1/auth/logout", json=latest).status_code == 204
    assert client.post("/api/v1/auth/refresh", json=latest).status_code == 401


def test_response_headers(client):
    response = client.get("/api/v1/users/me", headers={"X-Request-ID": "trace-me-1"})
    assert response.headers["X-Request-ID"] == "trace-me-1"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert client.get("/health").headers["X-Request-ID"]
    disclosed = {"Via", "X-Kong-Proxy-Latency", "X-Kong-Upstream-Latency"}
    assert not disclosed & {name.title() for name in response.headers}


def test_cors_allows_only_configured_origins(client):
    def preflight(origin, path="/api/v1/users/me"):
        return client.options(
            path,
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        ).headers.get("Access-Control-Allow-Origin")

    allowed = ENV["CORS_ORIGINS"].split(",")[0].strip()
    for path in ("/", "/health", "/api/v1/auth/login", "/api/v1/users/me", "/api/v1/products"):
        assert preflight(allowed, path) == allowed, path
    assert preflight("https://evil.example") != "https://evil.example"


def test_oversized_bodies_are_refused(client):
    assert client.post("/api/v1/auth/refresh", content=b"x" * 1_100_000).status_code == 413


def test_access_log_traces_requests_without_secrets(client):
    request_id = f"log-{time.time_ns()}"
    client.post(
        "/api/v1/auth/refresh?token=sensitive-value",
        json={"refresh_token": "unknown"},
        headers={"X-Request-ID": request_id, "X-Consumer-Username": "forged-identity"},
    )
    line = kong_access_log(request_id)
    entry = json.loads(line)
    assert (entry["path"], entry["status"]) == ("/api/v1/auth/refresh", "401")
    assert "sensitive-value" not in line
    assert "forged-identity" not in line


def test_admin_api_is_not_published():
    for port in (8001, 8100):
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=2).close()


def test_prometheus_scrapes_every_target():
    for _ in range(30):
        response = httpx.get("http://127.0.0.1:9090/api/v1/targets?state=active").json()
        health = {t["labels"]["job"]: t["health"] for t in response["data"]["activeTargets"]}
        if len(health) == 4 and set(health.values()) == {"up"}:
            return
        time.sleep(1)
    raise AssertionError(health)


def test_login_rate_limit_cannot_be_dodged(client):
    """Spelling the path differently must not open a separate allowance."""
    limit = int(ENV["LOGIN_RATE_LIMIT_PER_MINUTE"])
    spellings = [
        "/api/v1/auth/login",
        "/api/auth/login",
        "/api/auth//login",
        "/api/auth/%6Cogin",
        "/api/auth/x/../login",
    ]
    # An invalid body never reaches the password check, so no account is locked.
    statuses = [
        client.post(httpx.URL(HTTPS + spellings[n % len(spellings)]), json={}).status_code
        for n in range(2 * limit + 1)
    ]
    assert 429 in statuses
    assert statuses.count(422) <= 2 * limit  # the window may roll over once
    assert login_status_after_limit(client) == 429


def login_status_after_limit(client):
    return client.post("/api/v1/auth/login", json={}).status_code
