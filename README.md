# Kong API Gateway Platform

A self-contained API gateway: Kong in DB-less mode in front of FastAPI services, with token-based login, shared rate limiting, health-based routing and monitoring. Runs on Docker Compose; developed on Windows 11 with Docker Desktop.

```text
                       ┌──────────── edge-net ───────────┐
 client ── 8000/8443 ──► Kong ──► auth-service ──► PostgreSQL   (data-net)
                          │  ├──► users-service
                          │  └──► products-service
                          └─────► Redis (rate-limit counters)   (cache-net)
 Prometheus ◄── metrics from Kong and every service ──► Grafana
```

Only Kong is reachable by clients. Services, PostgreSQL and Redis sit on internal networks with no route to the host or the internet.

## Quick start

Docker is the only requirement. From the project root:

```powershell
docker run --rm -v "${PWD}:/work" -w /work python:3.12-slim python scripts/bootstrap.py
docker compose up -d --build --wait
powershell -ExecutionPolicy Bypass -File tests\smoke-tests.ps1
```

`bootstrap.py` creates `.env` with random secrets, the JWT signing key and a self-signed TLS certificate. It never overwrites existing files. The demo password and partner API key are in `.env`.

| What | Where |
|---|---|
| API | http://localhost:8000, https://localhost:8443 |
| Grafana | http://localhost:3000 (user `admin`, password in `.env`) |
| Prometheus | http://localhost:9090 |

New to the project? The [setup and start guide](docs/SETUP.md) covers prerequisites, each step in detail and troubleshooting.

## Using the API

To try every endpoint in a browser, run `docker compose --profile dev up -d` and open http://localhost:5173.

```powershell
$base = "http://localhost:8000"
$body = @{ username = "demo"; password = "<DEMO_PASSWORD from .env>" } | ConvertTo-Json
$login = Invoke-RestMethod -Method Post "$base/api/v1/auth/login" -ContentType application/json -Body $body

Invoke-RestMethod "$base/api/v1/users/me" -Headers @{ Authorization = "Bearer $($login.access_token)" }
Invoke-RestMethod "$base/partner/v1/catalog" -Headers @{ apikey = "<PARTNER_API_KEY from .env>" }
```

| Public path | Method | Access | Limit per minute |
|---|---|---|---|
| `/` | GET | Public, lists the endpoints below | 100 per IP |
| `/health` | GET | Public, answered by Kong | 100 per IP |
| `/api/v1/auth/login` | POST | Public | 10 per IP |
| `/api/v1/auth/refresh`, `/logout` | POST | Refresh token in body | 100 per IP |
| `/api/v1/users/me` | GET | Token | 100 per IP |
| `/api/v1/users` | GET | Token with `users:read` | 100 per IP |
| `/api/v1/products` | GET | Token with `products:read` | 100 per IP |
| `/partner/v1/catalog` | GET | API key in `apikey` header | 60 per partner |

The unversioned paths (`/api/users`, `/partner/catalog` and so on) still work. New clients should use `/v1`.

## How requests are protected

- **Tokens.** Access tokens are RS256-signed and last 15 minutes. Only auth-service holds the private key. Kong checks signature and expiry; each service checks again and also enforces issuer, audience and scope.
- **Sessions.** Refresh tokens work once and are replaced on each use. Replaying a spent one ends that session. Sessions last at most 12 hours. Logging out stops refreshes; an access token already issued stays valid until it expires.
- **Passwords.** Stored as Argon2id hashes. Five failures lock the account for 15 minutes. Clients get the same error whatever the reason; the actual reason is in the `auth_events` table.
- **Edge.** Identity headers sent by clients are discarded, bodies over 1 MB are refused, and credentials are only accepted in headers. The Kong Admin API listens only inside its own container.
- **Containers.** No privilege escalation, all capabilities dropped except where needed, and read-only filesystems for everything but PostgreSQL and Grafana.

## Behaviour during failures

| Failure | Effect |
|---|---|
| A service, or the database behind it, is down | Kong stops routing to it within about 10 seconds and returns 503 at once. Other routes are unaffected. |
| Redis is down | Traffic continues **without rate limits**, about 0.3 s slower per request. Account lockout still applies. |
| A service is scaled or recreated | Kong finds the new addresses within about 10 seconds. |

## Operations

### Change settings

All settings are in `.env` and described in `.env.example`.

```powershell
docker compose up -d
# After changing .env or kong/kong.yml.template, apply it to Kong without downtime:
docker compose run --rm config-renderer
docker compose exec kong kong reload
```

### Manage users

```powershell
docker compose run --rm auth-migrate python -m app.cli set-user alice --scope "users:read products:read"
docker compose run --rm auth-migrate python -m app.cli disable-user alice
```

`set-user` creates a user, or resets password, scopes and lockout for an existing one. Changing the password ends their sessions. The demo user is synced from `.env` whenever the stack starts; to retire it, empty `DEMO_USERNAME` and then disable the user.

### Rotate the signing key

Nobody is logged out if you follow the order:

1. Create a key: `docker run --rm -v "${PWD}:/work" -w /work python:3.12-slim python scripts/bootstrap.py --new-jwt-key key-2`
2. Make everything accept it: apply the Kong configuration as above, then `docker compose restart users-service products-service`.
3. Sign with it: set `JWT_ACTIVE_KID=key-2` in `.env`, then `docker compose up -d auth-service`.
4. After 15 minutes, delete the old `.pem` from `secrets/jwt-private` and `secrets/jwt-public`, and repeat step 2.

If a key has leaked, delete it immediately instead of waiting.

### Scale a service

```powershell
docker compose up -d --no-deps --scale products-service=3 products-service
```

### Back up and restore the database

```powershell
docker compose exec postgres pg_dump -U gateway_app -Fc -f /tmp/gateway.dump gateway_app
docker compose cp postgres:/tmp/gateway.dump ./gateway.dump

docker compose cp ./gateway.dump postgres:/tmp/gateway.dump
docker compose exec postgres pg_restore -U gateway_app -d gateway_app --clean --if-exists /tmp/gateway.dump
```

### Troubleshoot

Logs are JSON. Every response carries an `X-Request-ID`, and the same value appears in the logs of Kong and the service that handled it:

```powershell
docker compose logs kong auth-service | Select-String "<request id>"
```

Alert rules are in `monitoring/alerts.yml` and shown at http://localhost:9090/alerts.

### Stop

```powershell
docker compose down      # keeps data
docker compose down -v   # deletes the database, metrics and Grafana data
```

## Development

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1
pip install ./common -r auth-service/requirements.txt -r requirements-dev.txt
ruff check .; ruff format --check .
pytest common tests/unit       # no stack needed
pytest tests/integration       # needs the running stack
```

`pytest auth-service` needs a disposable PostgreSQL database; see the top of `auth-service/tests/test_auth_flow.py`. CI runs everything, plus a dependency vulnerability check.

Schema changes are Alembic migrations in `auth-service/migrations` and run automatically at startup.

**To add a service**, copy `products-service`, then add it to `docker-compose.yml`, `kong/kong.yml.template` (upstream, service, route and the `gateway-index` list) and `monitoring/prometheus.yml`. Serve the API under `/v1`: Kong forwards only there, which keeps `/metrics` and `/health` private.

```text
common/             token checks, logging and metrics shared by the services
auth-service/       login, sessions, user administration, migrations
users-service/      sample service
products-service/   sample service, including the partner endpoint
kong/               gateway configuration template
scripts/            first-time setup and configuration rendering
monitoring/         Prometheus, alert rules, Grafana dashboard
docs/               setup and start guide
test-client/        browser page for trying the APIs, development only
tests/              unit, integration and smoke tests
```

## Before going to production

Settings to change in `.env`:

- [ ] `ENFORCE_HTTPS=true`, with a real certificate as `secrets/tls/tls.crt` and `tls.key`
- [ ] `GATEWAY_BIND=0.0.0.0` and `CORS_ORIGINS` set to your frontends
- [ ] `TRUSTED_PROXY_IPS` set if a load balancer sits in front; otherwise all clients share one rate limit. Docker Desktop has the same effect locally.
- [ ] `DEMO_USERNAME` empty

Not covered by this project, and needed for production:

- **High availability.** Compose runs one host with one Kong, Redis and PostgreSQL. Kong itself is stateless and shares limits through Redis, so it can be replicated on an orchestrator such as Kubernetes.
- **Secrets manager.** Secrets are in `.env` and `secrets/`, readable by anyone with access to the host or Docker.
- **Corporate identity.** No SSO, MFA or self-service password reset. For those, put an OIDC provider in place of auth-service; Kong OSS has no OIDC plugin, so register the provider's public keys as consumer credentials.
- **Alert delivery and central logs.** Alerts are evaluated but not sent anywhere; add Alertmanager. Ship container logs to a log platform.
- **Scheduled backups** and tested restores, encrypted connections to PostgreSQL and Redis, and a database role with fewer privileges than the owner account used here.
- **Real data.** users-service and products-service return fixed sample data.
