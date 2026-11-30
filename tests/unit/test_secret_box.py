"""The key ring of integration credentials (D-64)."""

import pytest

from app.core.credentials.service import Credentials
from app.core.errors import AppError, ErrorCode
from app.core.security.secret_box import SecretBox
from app.core.security.totp import new_key


def test_a_value_round_trips_in_any_script_under_the_current_key() -> None:
    box = SecretBox.parse(f"b:{new_key()},a:{new_key()}")
    token, key_id = box.encrypt("Pässwörд-1")
    assert key_id == "b" and "Pässwörд-1" not in token
    assert box.decrypt(token, key_id) == "Pässwörд-1"


def test_an_old_key_still_decrypts_and_a_missing_or_wrong_key_is_e1017() -> None:
    old_spec = f"a:{new_key()}"
    token, key_id = SecretBox.parse(old_spec).encrypt("secret")
    rotated = SecretBox.parse(f"b:{new_key()},{old_spec}")
    assert rotated.decrypt(token, key_id) == "secret"
    with pytest.raises(AppError) as missing:
        SecretBox.parse(f"b:{new_key()}").decrypt(token, key_id)
    assert missing.value.code == ErrorCode.SECRET_KEY_UNAVAILABLE
    with pytest.raises(AppError) as wrong:
        SecretBox.parse(f"a:{new_key()}").decrypt(token, key_id)
    assert wrong.value.code == ErrorCode.SECRET_KEY_UNAVAILABLE


@pytest.mark.parametrize(
    "spec", ["", "a", "a:", ":k", "a:not-a-key", "a:{k},a:{k}", "x" * 40 + ":{k}"]
)
def test_a_malformed_key_ring_is_refused_without_quoting_the_key(spec: str) -> None:
    key = new_key()
    with pytest.raises(ValueError) as refused:
        SecretBox.parse(spec.replace("{k}", key))
    assert key not in str(refused.value)


def test_neither_the_box_nor_credentials_show_a_secret_in_repr() -> None:
    key = new_key()
    assert key not in repr(SecretBox.parse(f"a:{key}"))
    assert "hunter2" not in repr(Credentials("1", "u", "hunter2"))
