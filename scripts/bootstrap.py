"""Create .env, JWT signing keys and a development TLS certificate.

Run from the project root, in a container so that the host needs only Docker:

    docker run --rm -v "${PWD}:/work" -w /work python:3.12-slim python scripts/bootstrap.py

Existing files are never overwritten. To add a signing key for rotation:

    ... python scripts/bootstrap.py --new-jwt-key 2027-01
"""

import argparse
import os
import re
import secrets
import subprocess
from pathlib import Path

SERVICE_UID = 10001  # appuser in the service images
KONG_UID = 1001  # kong in the Kong image

PRIVATE_KEYS = Path("secrets/jwt-private")
PUBLIC_KEYS = Path("secrets/jwt-public")
TLS = Path("secrets/tls")


def openssl(*arguments: str | Path) -> None:
    subprocess.run(["openssl", *map(str, arguments)], check=True, stderr=subprocess.DEVNULL)


def restrict(path: Path, uid: int) -> None:
    os.chown(path, uid, uid)
    path.chmod(0o400)


def create_env() -> None:
    target = Path(".env")
    if target.exists():
        print(".env exists, left unchanged")
        return
    template = Path(".env.example").read_text("utf-8")
    content = re.sub(r"REPLACE_WITH_\w+", lambda _: secrets.token_urlsafe(32), template)
    target.touch(mode=0o600)
    target.write_text(content, "utf-8")
    # The script runs as root; hand the file back to whoever owns the project.
    owner = Path(".").stat()
    os.chown(target, owner.st_uid, owner.st_gid)
    print("Created .env with random secrets")


def create_jwt_key(kid: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kid):
        raise SystemExit("Key ID may contain only letters, digits, '-' and '_'.")
    private, public = PRIVATE_KEYS / f"{kid}.pem", PUBLIC_KEYS / f"{kid}.pem"
    if private.exists() or public.exists():
        print(f"JWT key {kid} exists, left unchanged")
        return
    PRIVATE_KEYS.mkdir(parents=True, exist_ok=True)
    PUBLIC_KEYS.mkdir(parents=True, exist_ok=True)
    openssl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", private)
    openssl("pkey", "-in", private, "-pubout", "-out", public)
    restrict(private, SERVICE_UID)
    public.chmod(0o444)
    print(f"Created JWT signing key {kid}")


def create_tls_certificate() -> None:
    certificate, key = TLS / "tls.crt", TLS / "tls.key"
    if certificate.exists() or key.exists():
        print("TLS certificate exists, left unchanged")
        return
    TLS.mkdir(parents=True, exist_ok=True)
    openssl(
        *("req", "-x509", "-newkey", "rsa:2048", "-noenc", "-days", "365"),
        *("-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"),
        *("-keyout", key, "-out", certificate),
    )
    restrict(key, KONG_UID)
    certificate.chmod(0o444)
    print("Created self-signed TLS certificate for localhost")


def active_kid() -> str:
    match = re.search(r"^JWT_ACTIVE_KID=(\S+)", Path(".env").read_text("utf-8"), re.MULTILINE)
    if not match:
        raise SystemExit("JWT_ACTIVE_KID is missing from .env")
    return match.group(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--new-jwt-key", metavar="KID", help="only create this signing key")
    args = parser.parse_args()
    if args.new_jwt_key:
        create_jwt_key(args.new_jwt_key)
        return
    create_env()
    create_jwt_key(active_kid())
    create_tls_certificate()


if __name__ == "__main__":
    main()
