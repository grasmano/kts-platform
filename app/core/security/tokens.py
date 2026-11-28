"""Random tokens and their stored form (SECURITY_BASELINE §3.1, §4).

Session tokens, one-time links and recovery codes are high-entropy random values, so a SHA-256
digest is enough to store them: the database never holds a usable token.
"""

import hashlib
import hmac
import secrets


def new_token() -> str:
    """256 bits, URL-safe."""
    return secrets.token_urlsafe(32)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
