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
ECDSA = host_line(b"ecdsa-sha2-nistp256", b"nistp256", b"\x04" + b"\x02" * 64)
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
