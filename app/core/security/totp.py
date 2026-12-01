"""TOTP (RFC 6238, 30 s, window +-1 step) with encrypted secrets (SECURITY_BASELINE §3, §6.1).

Secrets are encrypted with Fernet. The key ring comes from ``KTS_TOTP_KEYS``:
``"<key_id>:<key>,<key_id>:<key>"``, the first key is current and encrypts, every key decrypts.
Each stored secret carries the ``key_id`` it was encrypted with, so an old backup restores with the
key version named in its manifest (§6.1).
"""

import hmac
import secrets
import time
from dataclasses import dataclass
from typing import Final
from urllib.parse import quote

import pyotp
import segno
from cryptography.fernet import Fernet, InvalidToken

from app.core.errors import AppError, ErrorCode

STEP_SECONDS: Final = 30
WINDOW_STEPS: Final = 1
ISSUER: Final = "KTS Platform"


@dataclass(frozen=True)
class KeyRing:
    current_id: str
    keys: dict[str, Fernet]

    @classmethod
    def parse(cls, spec: str) -> "KeyRing":
        keys: dict[str, Fernet] = {}
        order: list[str] = []
        for part in spec.split(","):
            key_id, sep, key = part.strip().partition(":")
            if not sep or not key_id or not key or len(key_id) > 32 or key_id in keys:
                raise ValueError("KTS_TOTP_KEYS must be '<key_id>:<fernet key>' items")
            keys[key_id] = Fernet(key.encode("ascii"))
            order.append(key_id)
        if not order:
            raise ValueError("KTS_TOTP_KEYS is empty")
        return cls(current_id=order[0], keys=keys)

    def encrypt(self, secret: str) -> tuple[str, str]:
        token = self.keys[self.current_id].encrypt(secret.encode("ascii"))
        return token.decode("ascii"), self.current_id

    def decrypt(self, token: str, key_id: str) -> str:
        key = self.keys.get(key_id)
        if key is None:
            raise AppError(ErrorCode.MFA_KEY_UNAVAILABLE)
        try:
            return key.decrypt(token.encode("ascii")).decode("ascii")
        except InvalidToken as exc:
            raise AppError(ErrorCode.MFA_KEY_UNAVAILABLE) from exc


def new_key() -> str:
    return Fernet.generate_key().decode("ascii")


def new_secret() -> str:
    return pyotp.random_base32(length=32)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP_SECONDS)


def matching_step(secret: str, code: str, last_step: int | None, now: float | None = None) -> int:
    """The time step the code belongs to, or -1. A step at or before ``last_step`` never matches."""
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return -1
    totp = pyotp.TOTP(secret, interval=STEP_SECONDS)
    step_now = current_step(now)
    for step in range(step_now - WINDOW_STEPS, step_now + WINDOW_STEPS + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(totp.at(step * STEP_SECONDS), code):
            return step
    return -1


def provisioning_uri(secret: str, login: str) -> str:
    return pyotp.TOTP(secret, interval=STEP_SECONDS).provisioning_uri(
        name=login, issuer_name=ISSUER
    )


def qr_data_uri(uri: str) -> str:
    """An SVG QR code as a data: URI (CSP allows img-src data:); generated locally.

    A standalone SVG document with its namespace: an ``<img>`` does not draw the HTML-inline form
    (no ``xmlns``), and the code stayed blank on the enrollment page."""
    return segno.make(uri, error="m").svg_data_uri(scale=5, dark="#000000", light="#ffffff")


def grouped(secret: str) -> str:
    """The secret in groups of four, for typing it into an authenticator by hand."""
    return " ".join(secret[i : i + 4] for i in range(0, len(secret), 4))


def new_recovery_codes(count: int = 10) -> list[str]:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = []
    for _ in range(count):
        raw = "".join(secrets.choice(alphabet) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def normalise_recovery_code(code: str) -> str:
    return code.strip().lower().replace(" ", "").replace("-", "")


def issuer_label() -> str:
    return quote(ISSUER)
