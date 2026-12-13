# Setup and Start Guide

How to set up the API gateway on a new machine, start every service and confirm that it works. Allow about 15 minutes, most of it for the first download.

Commands are for Windows PowerShell and run from the project root unless stated otherwise. For Linux and macOS, see [Differences on Linux and macOS](#differences-on-linux-and-macos).

For the API reference, security design and day-to-day operations, see the [README](../README.md).

## 1. What you will be running

| Service | Purpose | Address on your machine |
|---|---|---|
| `kong` | The gateway; the only entry point for API clients | http://localhost:8000, https://localhost:8443 |
| `auth-service` | Login, token refresh, logout | Through Kong: `/api/v1/auth` |
| `users-service` | Sample users API | Through Kong: `/api/v1/users` |
| `products-service` | Sample products API and partner catalog | Through Kong: `/api/v1/products`, `/partner/v1/catalog` |
| `postgres` | Users, sessions and login history | Not published |
| `redis` | Rate-limit counters | Not published |
| `prometheus` | Metrics and alerts | http://localhost:9090 |
| `grafana` | Dashboards | http://localhost:3000 |

Two more containers do one job at startup and then exit:

- `config-renderer` builds Kong's configuration from `kong/kong.yml.template` and `.env`.
- `auth-migrate` updates the database schema and creates the demo user.

## 2. Prerequisites

| Requirement | Notes |
|---|---|
| Docker Desktop, or Docker Engine with Compose | Tested with Docker 29.7 and Compose 5.5. On Windows, use Linux containers (the default). |
| Memory | At least 4 GB available to Docker |
| Disk | About 5 GB for images |
| Free ports | 8000, 8443, 3000 and 9090 |
| Internet access | For the first build |

You don't need Python, Kong or PostgreSQL on your machine.

Check that Docker is running:

```powershell
docker version
docker compose version
```

`docker version` must show both a **Client** and a **Server** section. If Server is missing, start Docker Desktop.

Check that the ports are free. No output means they are:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 8000,8443,3000,9090 -ErrorAction SilentlyContinue
```

## 3. Set up

Do this once per machine.

### 3.1 Open the project folder

```powershell
cd C:\DataEngineering\api-gateway
```

Replace the path with wherever you put the project.

### 3.2 Generate configuration and keys

```powershell
docker run --rm -v "${PWD}:/work" -w /work python:3.12-slim python scripts/bootstrap.py
```

Expected output:

```text
Created .env with random secrets
Created JWT signing key key-1
Created self-signed TLS certificate for localhost
```

| Created | Contents |
|---|---|
| `.env` | All settings and passwords |
| `secrets/jwt-private`, `secrets/jwt-public` | Key pair for signing and checking login tokens |
| `secrets/tls` | Development HTTPS certificate for `localhost`, valid for one year |

Running it again is safe: files that exist are left unchanged.

> **Keep these private.** Git ignores `.env` and `secrets/`. Don't commit them, and don't send them by email or chat. Each developer should generate their own.

### 3.3 Review settings (optional)

The defaults work for local development. Open `.env` if you need to change any of these:

| Setting | Default | Change it when |
|---|---|---|
| `CORS_ORIGINS` | `http://localhost:5173` | Your frontend runs on another address. Separate several with commas. |
| `GATEWAY_BIND` | `127.0.0.1` | Other machines must reach the gateway: use `0.0.0.0` |
| `ENFORCE_HTTPS` | `false` | The API should refuse plain HTTP: use `true` |
| `RATE_LIMIT_PER_MINUTE` | `100` | The general limit per client is too low or too high |

Choose your passwords now if you want your own. PostgreSQL and Grafana store theirs on first start, so [changing them later](#password-changes-in-env-have-no-effect) takes an extra step. `DEMO_PASSWORD` needs at least 12 characters.

## 4. Start

### 4.1 Start everything

```powershell
docker compose up -d --build --wait
```

The first run downloads and builds images and can take several minutes. Later starts take under a minute. The command returns when every service is ready.

Compose starts services in this order:

1. `postgres`, `redis`, `users-service`, `products-service`, `prometheus` and `config-renderer`
2. `auth-migrate`, once PostgreSQL is ready, and `grafana`, once Prometheus is ready
3. `auth-service`, once the migrations succeed
4. `kong`, once all of the services above that it depends on are ready

### 4.2 Check the status

```powershell
docker compose ps -a
```

| Service | Expected status |
|---|---|
| `kong`, `auth-service`, `users-service`, `products-service`, `postgres`, `redis`, `prometheus` | `Up (healthy)` |
| `grafana` | `Up` |
| `config-renderer`, `auth-migrate` | `Exited (0)`, which is normal |

### 4.3 Start or update one service

```powershell
# Start one service, along with what it depends on
docker compose up -d --wait auth-service

# Rebuild and restart one service after changing its code
docker compose up -d --build --wait users-service

# Restart without rebuilding
docker compose restart products-service
```

API calls always go through Kong, so start `kong` as well to call a service from your machine. Starting `kong` brings up every API service, PostgreSQL and Redis, but not the monitoring tools.

After a change in `common/`, rebuild all three API services by running the command in 4.1.

## 5. Verify

### 5.1 Run the smoke tests

```powershell
powershell -ExecutionPolicy Bypass -File tests\smoke-tests.ps1
```

The last line should be `Smoke tests passed`. The script reads its credentials from `.env` and works only while `ENFORCE_HTTPS=false`.

### 5.2 Try it by hand

Check that the gateway responds:

```powershell
Invoke-RestMethod http://localhost:8000/health
```

Log in and call a protected API. Replace the placeholder with `DEMO_PASSWORD` from `.env`:

```powershell
$body = @{ username = "demo"; password = "<DEMO_PASSWORD>" } | ConvertTo-Json
$login = Invoke-RestMethod -Method Post http://localhost:8000/api/v1/auth/login -ContentType application/json -Body $body
$headers = @{ Authorization = "Bearer $($login.access_token)" }

Invoke-RestMethod http://localhost:8000/api/v1/users/me -Headers $headers
Invoke-RestMethod http://localhost:8000/api/v1/products -Headers $headers
```

Call the partner API with `PARTNER_API_KEY` from `.env`:

```powershell
Invoke-RestMethod http://localhost:8000/partner/v1/catalog -Headers @{ apikey = "<PARTNER_API_KEY>" }
```

Check HTTPS. The certificate is self-signed, so the command names it explicitly; browsers will show a warning.

```powershell
curl.exe --cacert secrets/tls/tls.crt --ssl-no-revoke https://localhost:8443/health
```

### 5.3 Use the browser test client

```powershell
docker compose --profile dev up -d --wait
```

Open http://localhost:5173 and choose **Run all checks**. You can also sign in and call each API to see its response. The forms are filled in from `.env`.

The client shows the demo credentials to anyone using your computer, so it starts only with `--profile dev`. Don't run it in production. To remove it:

```powershell
docker compose rm -sf test-client
```

### 5.4 Open the monitoring tools

- **Grafana**, http://localhost:3000: sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from `.env`. The API Gateway dashboard is the home page. Graphs need a minute or two of traffic.
- **Prometheus**, http://localhost:9090/targets: every target should be `UP`.

## 6. Stop

If you started the test client, add `--profile dev` after `docker compose` in the commands below so that it stops too.

```powershell
docker compose stop      # pause; "docker compose start" resumes
docker compose down      # remove the containers, keep all data
```

To start again after either one, run `docker compose up -d --wait`.

> **Warning:** `docker compose down -v` also deletes all users, login history, metrics and Grafana data. Use it only to start over.

## 7. Troubleshooting

Start with the status and the logs of whichever service is not healthy:

```powershell
docker compose ps -a
docker compose logs --tail 50 kong
```

| Symptom | Cause and fix |
|---|---|
| `Run scripts/bootstrap.py to create .env` | Setup is incomplete. Do [step 3.2](#32-generate-configuration-and-keys). |
| `port is already allocated`, or an error about access to a socket | Another program uses the port. The check in section 2 shows which port; stop that program. |
| `config-renderer` exits with code 1 | A setting in `.env` is invalid. `docker compose logs config-renderer` names it. |
| `auth-migrate` exits with code 1 | Often a changed database password, see below, or a `DEMO_PASSWORD` under 12 characters. Check `docker compose logs auth-migrate`. |
| 401 on login | Wrong password, or the account is locked after five failures. See below. |
| 401 on other API calls | The token is missing or older than 15 minutes. Log in again. |
| 403 | The user lacks the scope that the API requires. |
| 426 | `ENFORCE_HTTPS=true`. Use `https://localhost:8443`. |
| 429 | Rate limit reached. Wait for the number of seconds in the `Retry-After` header. |
| 503 | A service behind Kong is unhealthy. Find it with `docker compose ps`, then read its logs. |

### The account is locked

Wait 15 minutes, or reset the demo user from `.env`:

```powershell
docker compose run --rm auth-migrate python -m app.cli seed-demo
```

To see why logins failed:

```powershell
docker compose exec postgres psql -U gateway_app -d gateway_app -c "SELECT created_at, username, event_type FROM auth_events ORDER BY id DESC LIMIT 10"
```

### Password changes in .env have no effect

PostgreSQL and Grafana save their password on first start and ignore later changes in `.env`. Set the new password in the running service too:

```powershell
# PostgreSQL: use the same value as POSTGRES_PASSWORD, then apply .env
docker compose exec postgres psql -U gateway_app -d gateway_app -c "ALTER ROLE gateway_app PASSWORD '<new password>'"
docker compose up -d --wait

# Grafana
docker compose exec grafana grafana cli admin reset-admin-password "<new password>"
```

For `DEMO_PASSWORD`, running `docker compose up -d --wait` is enough. For other settings, see [Change settings](../README.md#change-settings) in the README.

### Start over

This **deletes all data** and creates new secrets:

```powershell
docker compose down -v
Remove-Item .env
Remove-Item -Recurse secrets
```

Then continue from [step 3.2](#32-generate-configuration-and-keys).

## Differences on Linux and macOS

The `docker` commands are the same. The differences are:

- **Check ports:** `lsof -nP -iTCP -sTCP:LISTEN | grep -E ':(8000|8443|3000|9090) '`
- **Smoke tests:** the script needs PowerShell. Without it, use the integration tests described under [Development](../README.md#development).
- **HTTPS check:** `curl --cacert secrets/tls/tls.crt https://localhost:8443/health`
- **Start over:** on Linux, the key files belong to container users, so use `sudo rm -rf .env secrets`.

## Next steps

- [Manage users, rotate keys, scale and back up](../README.md#operations)
- [Develop and add a service](../README.md#development)
- [Prepare for production](../README.md#before-going-to-production): this setup is for development and is not ready to expose to the internet as it is.
