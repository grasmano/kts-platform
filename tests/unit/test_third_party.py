"""Vendored browser files match the versions and checksums in docs/THIRD_PARTY.md (SECURITY §10)."""

import hashlib
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
REGISTRY = PROJECT_ROOT / "docs" / "THIRD_PARTY.md"
VENDOR_DIR = PROJECT_ROOT / "app" / "core" / "web" / "static" / "vendor"
ROW = re.compile(r"^\|[^|]+\|[^|]+\|[^|]+\|[^|]+\| `([^`]+)` \| `([0-9a-f]{64})` \|$", re.M)


def registered() -> dict[str, str]:
    return dict(ROW.findall(REGISTRY.read_text(encoding="utf-8")))


def test_every_registered_file_matches_its_checksum() -> None:
    rows = registered()
    assert rows, "no vendored files registered"
    for relative, expected in rows.items():
        content = (PROJECT_ROOT / relative).read_bytes()
        assert hashlib.sha256(content).hexdigest() == expected, relative


DATA_FILES = {"app/core/security/common-passwords.txt"}


def test_every_vendored_file_is_registered() -> None:
    on_disk = {
        path.relative_to(PROJECT_ROOT).as_posix()
        for path in VENDOR_DIR.rglob("*")
        if path.is_file()
    }
    assert on_disk | DATA_FILES == set(registered())


def test_vendored_bootstrap_is_the_registered_version() -> None:
    header = (VENDOR_DIR / "bootstrap" / "css" / "bootstrap.min.css").read_text(encoding="utf-8")
    assert "Bootstrap  v5.3.8" in header[:200]
