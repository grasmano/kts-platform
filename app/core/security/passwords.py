"""Password hashing and policy (SECURITY_BASELINE §3).

- argon2id, RFC 9106 low-memory profile: t=3, m=64 MiB, p=4. Parameters live in the hash; a hash
  made with older parameters is recomputed at the next successful sign-in.
- Policy: 12-128 characters, no composition rules, not in the common-password list, not equal to
  the login. The list is ``common-passwords.txt`` (docs/THIRD_PARTY.md).
"""

from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_LENGTH: Final = 12
MAX_LENGTH: Final = 128
COMMON_PASSWORDS_FILE: Final = Path(__file__).resolve().parent / "common-passwords.txt"

_HASHER: Final = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)


class PasswordProblem(StrEnum):
    TOO_SHORT = "too_short"
    TOO_LONG = "too_long"
    COMMON = "common"
    EQUALS_LOGIN = "equals_login"


@cache
def common_passwords() -> frozenset[str]:
    lines = COMMON_PASSWORDS_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(line.strip().casefold() for line in lines if line.strip())


def password_problems(password: str, login: str) -> list[PasswordProblem]:
    problems: list[PasswordProblem] = []
    if len(password) < MIN_LENGTH:
        problems.append(PasswordProblem.TOO_SHORT)
    if len(password) > MAX_LENGTH:
        problems.append(PasswordProblem.TOO_LONG)
    folded = password.casefold()
    if folded in common_passwords():
        problems.append(PasswordProblem.COMMON)
    if login and folded == login.casefold():
        problems.append(PasswordProblem.EQUALS_LOGIN)
    return problems


def hash_password(password: str) -> str:
    return _HASHER.hash(password)


@cache
def _dummy_hash() -> str:
    # Verified for unknown logins, so the response time does not reveal whether a login exists.
    return _HASHER.hash("timing-equaliser-not-a-real-password")


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant work whether or not the user exists or has a password."""
    try:
        return _HASHER.verify(stored_hash or _dummy_hash(), password) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _HASHER.check_needs_rehash(stored_hash)
