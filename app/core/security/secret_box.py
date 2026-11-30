"""Encryption of integration credentials (D-64, SECURITY_BASELINE §6, §6.1).

The key ring comes from ``KTS_SECRET_KEYS``, in the format of ``KTS_TOTP_KEYS``:
``"<key_id>:<Fernet key>,<key_id>:<Fernet key>"``. The first key is current and encrypts, every key
decrypts. It is a key of its own, kept apart from the TOTP key and from the database: a copy of
the database alone never yields an integration password. Each stored value carries the
``key_id`` it was encrypted with, so ``rotate-secret-key`` can move values to a new key and an old
backup restores with the key version named in its manifest.
"""

from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

from app.core.errors import AppError, ErrorCode


@dataclass(frozen=True)
class SecretBox:
    current_id: str
    keys: dict[str, Fernet]

    def __repr__(self) -> str:
        return f"SecretBox(current_id={self.current_id!r}, keys={sorted(self.keys)!r})"

    @classmethod
    def parse(cls, spec: str) -> "SecretBox":
        keys: dict[str, Fernet] = {}
        order: list[str] = []
        for part in spec.split(","):
            key_id, sep, key = part.strip().partition(":")
            if not sep or not key_id or not key or len(key_id) > 32 or key_id in keys:
                raise ValueError("KTS_SECRET_KEYS must be '<key_id>:<fernet key>' items")
            try:
                keys[key_id] = Fernet(key.encode("ascii"))
            except (ValueError, UnicodeEncodeError) as exc:
                # The message of the library may quote the key: it is not passed on.
                raise ValueError("KTS_SECRET_KEYS holds a key that is not a Fernet key") from exc
            order.append(key_id)
        if not order:
            raise ValueError("KTS_SECRET_KEYS is empty")
        return cls(current_id=order[0], keys=keys)

    def encrypt(self, value: str) -> tuple[str, str]:
        token = self.keys[self.current_id].encrypt(value.encode("utf-8"))
        return token.decode("ascii"), self.current_id

    def decrypt(self, token: str, key_id: str) -> str:
        key = self.keys.get(key_id)
        if key is None:
            raise AppError(ErrorCode.SECRET_KEY_UNAVAILABLE)
        try:
            return key.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError) as exc:
            raise AppError(ErrorCode.SECRET_KEY_UNAVAILABLE) from exc
