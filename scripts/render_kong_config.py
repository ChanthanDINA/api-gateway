"""Render Kong's declarative configuration from the template and environment.

Uses only the standard library so that it runs in a stock Python image.
"""

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path

KONG_UID = 1001
PLACEHOLDER = re.compile(r"__[A-Z][A-Z_]*__")


def _secret(env: Mapping[str, str], name: str, minimum: int) -> str:
    value = env.get(name, "")
    if len(value) < minimum or value.startswith("REPLACE_") or value.endswith("change-me"):
        raise SystemExit(f"{name} must be changed and at least {minimum} characters.")
    return value


def _positive_int(env: Mapping[str, str], name: str) -> int:
    value = env.get(name, "")
    if not value.isdecimal() or int(value) < 1:
        raise SystemExit(f"{name} must be a positive whole number.")
    return int(value)


def _flag(env: Mapping[str, str], name: str) -> bool:
    value = env.get(name, "").lower()
    if value not in ("true", "false"):
        raise SystemExit(f"{name} must be true or false.")
    return value == "true"


def _cors_origins(env: Mapping[str, str]) -> list[str]:
    origins = [origin.strip() for origin in env.get("CORS_ORIGINS", "").split(",")]
    origins = [origin for origin in origins if origin]
    # Kong treats an empty list as "allow all", so require an explicit choice.
    if not origins:
        raise SystemExit("CORS_ORIGINS must list at least one origin.")
    for origin in origins:
        # Kong interprets anything else as a regular expression.
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(:\d+)?", origin):
            raise SystemExit(f"CORS_ORIGINS contains an invalid origin: {origin}")
    return origins


def _jwt_credentials(key_dir: Path) -> list[dict[str, str]]:
    credentials = [
        {"key": path.stem, "algorithm": "RS256", "rsa_public_key": path.read_text("utf-8")}
        for path in sorted(key_dir.glob("*.pem"))
    ]
    if not credentials:
        raise SystemExit("No JWT public keys found. Run scripts/bootstrap.py first.")
    if any("PRIVATE KEY" in credential["rsa_public_key"] for credential in credentials):
        raise SystemExit("A private key was found among the JWT public keys.")
    return credentials


def render(template: str, env: Mapping[str, str], key_dir: Path) -> str:
    enforce_https = _flag(env, "ENFORCE_HTTPS")
    headers = [
        "X-Content-Type-Options:nosniff",
        "X-Frame-Options:DENY",
        "Referrer-Policy:no-referrer",
    ]
    if enforce_https:
        headers.append("Strict-Transport-Security:max-age=31536000; includeSubDomains")

    values = {
        "__API_PROTOCOLS__": ["https"] if enforce_https else ["http", "https"],
        "__SECURITY_HEADERS__": headers,
        "__CORS_ORIGINS__": _cors_origins(env),
        "__RATE_LIMIT_PER_MINUTE__": _positive_int(env, "RATE_LIMIT_PER_MINUTE"),
        "__LOGIN_RATE_LIMIT_PER_MINUTE__": _positive_int(env, "LOGIN_RATE_LIMIT_PER_MINUTE"),
        "__PARTNER_RATE_LIMIT_PER_MINUTE__": _positive_int(env, "PARTNER_RATE_LIMIT_PER_MINUTE"),
        "__REDIS_PASSWORD__": _secret(env, "REDIS_PASSWORD", 20),
        "__PARTNER_API_KEY__": _secret(env, "PARTNER_API_KEY", 32),
        "__JWT_CREDENTIALS__": _jwt_credentials(key_dir),
    }

    def substitute(match: re.Match[str]) -> str:
        name = match.group()
        if name == "__PLACEHOLDERS__":  # mentioned in the template's own comment
            return name
        if name not in values:
            raise SystemExit(f"Unknown placeholder in template: {name}")
        # JSON is valid YAML, and quoting here means no value can break out of
        # its field, whatever characters it contains.
        return json.dumps(values[name])

    return PLACEHOLDER.sub(substitute, template)


def main() -> None:
    rendered = render(
        Path("/templates/kong.yml.template").read_text("utf-8"), os.environ, Path("/jwt-public")
    )
    output = Path("/output/kong.yml")
    # Contains credentials: readable by Kong only. Windows bind mounts ignore this.
    temporary = output.with_suffix(".tmp")
    temporary.touch(mode=0o600)
    temporary.write_text(rendered, "utf-8")
    os.chown(temporary, KONG_UID, KONG_UID)
    temporary.replace(output)
    print("Kong declarative configuration rendered successfully.")


if __name__ == "__main__":
    main()
