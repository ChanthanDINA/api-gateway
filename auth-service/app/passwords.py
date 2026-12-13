from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# OWASP-recommended Argon2id parameters.
_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
# Hashing is deliberately expensive; bound it so a login flood cannot exhaust
# the container's memory.
_slots = BoundedSemaphore(4)


def hash_password(password: str) -> str:
    with _slots:
        return _hasher.hash(password)


# Verified when the username is unknown, so that response time does not reveal
# which usernames exist.
_DUMMY_HASH = hash_password("no-such-user")


def verify_password(password_hash: str | None, password: str) -> bool:
    with _slots:
        try:
            _hasher.verify(password_hash or _DUMMY_HASH, password)
        except (VerificationError, InvalidHashError):
            return False
    return password_hash is not None
