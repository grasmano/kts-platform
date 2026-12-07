"""backup.sh refuses an SFTP storage without its host key, before anything is dumped (security
review of Gate 5, owner 04.12.2026): rclone without a known_hosts file accepts any server, and a
man in the middle would get the storage password. Runs the script's own checks with sh; without
sh the tests are skipped, and the skip is visible in the pytest summary."""

import base64
import os
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "prod" / "backup" / "backup.sh"
SH = shutil.which("sh")
RECIPIENT = "age1" + "q" * 58
# A synthetic ed25519 key in the known_hosts form of a Storage Box (port 23).
KEY = "[u1.example.test]:23 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43
REFUSED = "KTS_OFFSITE_KNOWN_HOSTS must hold the storage's host key"


def ssh_string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def host_line(*fields: bytes, kind: str = "", tail: bytes = b"") -> str:
    """A known_hosts line of a synthetic key built field by field (RFC 4253 section 6.6)."""
    blob = b"".join(ssh_string(field) for field in fields) + tail
    name = kind or fields[0].decode()
    return f"[u1.example.test]:23 {name} {base64.b64encode(blob).decode()}"


ED25519 = host_line(b"ssh-ed25519", b"\x01" * 32)
# A real point of P-256: its generator (SEC 2, section 2.4.2), uncompressed.
P256_G = bytes.fromhex(
    "04"
    "6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296"
    "4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5"
)
ECDSA = host_line(b"ecdsa-sha2-nistp256", b"nistp256", P256_G)
# Review of Gate 5: fields of the right lengths, but the point lies off the curve. The format check
# cannot tell it; the image's rclone refuses it before any connection and nothing is dumped
# (tools/ci/sftp_host_key.sh, CI job prod-stack), so it is no example of a key that passes.
OFF_CURVE = host_line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x04" + b"\x02" * 64)
RSA = host_line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 256)
# Review of Gate 5: the inner length says 31, the 32 bytes of the key follow; the total is right.
BROKEN_LENGTH = host_line(
    b"ssh-ed25519", kind="ssh-ed25519", tail=struct.pack(">I", 31) + b"\x01" * 32
)

pytestmark = pytest.mark.skipif(SH is None, reason="sh is not installed")


def run(**env: str) -> subprocess.CompletedProcess[str]:
    assert SH is not None
    # The machine's own variables, without any of the stack's: only what the test names counts.
    base = {k: v for k, v in os.environ.items() if not k.startswith(("KTS_", "RCLONE_", "PG"))}
    base["KTS_BACKUP_AGE_RECIPIENT"] = RECIPIENT
    return subprocess.run(
        [SH, str(SCRIPT)],
        env={**base, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "known_hosts",
    [
        "",
        "not a key",
        f"{KEY}\nnot a key",
        # Base64, but no key (review of Gate 5): three zero bytes.
        "[storage.example]:23 ssh-ed25519 AAAA",
        # An ed25519 key under another type's name, and one byte short of a key.
        KEY.replace("ssh-ed25519", "ssh-rsa"),
        KEY[:-4] + "AAA=",
        # Field by field (review of Gate 5): a broken inner length with the right total, a byte
        # left over, a curve other than the type names, an RSA modulus too short for a key.
        BROKEN_LENGTH,
        # A bad character after a whole key: the decoding fails, though its first bytes pass.
        f"{ED25519}*",
        host_line(b"ssh-ed25519", b"\x01" * 32, tail=b"\x00"),
        host_line(b"ecdsa-sha2-nistp256", b"nistp384", b"\x04" + b"\x02" * 64),
        host_line(b"ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\xc3" * 64),
    ],
)
def test_an_sftp_storage_without_a_pinned_host_key_is_refused(known_hosts: str) -> None:
    done = run(
        KTS_BACKUP_REMOTE="offsite:kts",
        RCLONE_CONFIG_OFFSITE_TYPE="sftp",
        KTS_OFFSITE_KNOWN_HOSTS=known_hosts,
    )
    assert done.returncode == 1 and REFUSED in done.stderr


@pytest.mark.parametrize(
    "env",
    [
        {
            "KTS_BACKUP_REMOTE": "offsite:kts",
            "RCLONE_CONFIG_OFFSITE_TYPE": "sftp",
            "KTS_OFFSITE_KNOWN_HOSTS": KEY,
        },
        *(
            {
                "KTS_BACKUP_REMOTE": "offsite:kts",
                "RCLONE_CONFIG_OFFSITE_TYPE": "sftp",
                "KTS_OFFSITE_KNOWN_HOSTS": line,
            }
            for line in (ED25519, ECDSA, RSA, f"{ED25519}\n{RSA}")
        ),
        {"KTS_BACKUP_REMOTE": "offsite:kts", "RCLONE_CONFIG_OFFSITE_TYPE": "s3"},
        {"KTS_BACKUP_REMOTE": ""},
    ],
)
def test_a_pinned_key_or_another_storage_passes_the_check(env: dict[str, str]) -> None:
    """The script goes on past the check (and stops later: there is no /backups here)."""
    assert REFUSED not in run(**env).stderr


def test_a_copy_that_never_leaves_the_server_fails() -> None:
    """Review of Gate 5: an empty KTS_BACKUP_REMOTE used to end in success and a "BACKUP ok"."""
    refused = run(KTS_BACKUP_REMOTE="")
    assert refused.returncode == 1 and "a copy that never leaves the server" in refused.stderr
    local = run(KTS_BACKUP_REMOTE="", KTS_BACKUP_LOCAL_ONLY="1")
    assert "a copy that never leaves the server" not in local.stderr  # stops later: no /backups


def on_p256(point: bytes) -> bool:
    """y^2 = x^3 - 3x + b over the field of P-256 (SEC 2, section 2.4.2)."""
    p = 2**256 - 2**224 + 2**192 + 2**96 - 1
    b = int("5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B", 16)
    x, y = int.from_bytes(point[1:33], "big"), int.from_bytes(point[33:], "big")
    return point[0] == 4 and len(point) == 65 and (y * y - (x**3 - 3 * x + b)) % p == 0


def test_the_ecdsa_examples_are_what_they_say() -> None:
    """Review of Gate 5: the key that passes is a point of the curve; the one CI gives the real
    rclone (tools/ci/sftp_host_key.sh) is not, and is the same key as OFF_CURVE here."""
    assert on_p256(P256_G)
    off = b"\x04" + b"\x02" * 64
    assert not on_p256(off)
    assert OFF_CURVE == host_line(b"ecdsa-sha2-nistp256", b"nistp256", off)
    ci = (SCRIPT.parents[3] / "tools" / "ci" / "sftp_host_key.sh").read_text("utf-8")
    assert r's(b"\x04" + b"\x02" * 64)' in ci
