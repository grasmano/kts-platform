"""Pure parts of the restore drill (deploy/prod/restore_drill.py; SECURITY_BASELINE §14, §6.1).

The drill itself ran on the local staging (Gate 5, slice 2) and runs in CI (job prod-stack): a
copy made before the rotation of both keys is restored with the key versions of its manifest.
"""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "deploy" / "prod"))
import restore_drill


def test_env_file_is_read_without_quoting_or_comments() -> None:
    text = "# comment\n\nKTS_TOTP_KEYS=t2:abc=,t1:def=\nBROKEN\n KTS_RELEASE = v1 \n"
    assert restore_drill.parse_env_file(text) == {
        "KTS_TOTP_KEYS": "t2:abc=,t1:def=",
        "KTS_RELEASE": "v1",
    }


def test_key_ids_are_the_versions_only() -> None:
    assert restore_drill.key_ids("t2:abc=, t1:def=") == {"t2", "t1"}
    assert restore_drill.key_ids("") == set()


def test_a_copy_before_rotation_needs_the_old_versions() -> None:
    manifest = {"totp_key_ids": ["t1"], "secret_key_ids": ["s1"]}
    after_rotation = {"KTS_TOTP_KEYS": "t2:x", "KTS_SECRET_KEYS": "s2:y"}
    assert restore_drill.missing_key_ids(manifest, after_rotation) == {
        "KTS_TOTP_KEYS": ["t1"],
        "KTS_SECRET_KEYS": ["s1"],
    }
    offline = {"KTS_TOTP_KEYS": "t2:x,t1:z", "KTS_SECRET_KEYS": "s2:y,s1:w"}
    assert restore_drill.missing_key_ids(manifest, offline) == {}
    # A copy without any secret needs no key.
    assert restore_drill.missing_key_ids({"totp_key_ids": [], "secret_key_ids": []}, {}) == {}


def test_checksums_find_a_changed_file(tmp_path: Path) -> None:
    (tmp_path / "db.dump.age").write_bytes(b"one")
    (tmp_path / "uploads.tar.age").write_bytes(b"two")
    sums = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in (("db.dump.age", b"one"), ("uploads.tar.age", b"two"))
    )
    (tmp_path / "SHA256SUMS").write_text(sums, "utf-8")
    assert restore_drill.checksum_problems(tmp_path) == []
    (tmp_path / "uploads.tar.age").write_bytes(b"changed")
    assert restore_drill.checksum_problems(tmp_path) == ["uploads.tar.age: checksum differs"]


def test_row_counts_fail_only_on_a_missing_or_emptied_table() -> None:
    rows = restore_drill.compare_counts(
        {"core.app_user": 3, "core.audit_log": 40, "erply.sync_run": 5, "core.role": 4},
        {"core.app_user": 3, "core.audit_log": 42, "erply.sync_run": 0, "core.new": 1},
    )
    problems = {row.table: row.problem for row in rows}
    assert problems == {
        "core.app_user": "",
        # Counted just after the dump: a busy table may differ a little.
        "core.audit_log": "",
        "core.new": "",
        "core.role": "missing after restore",
        "erply.sync_run": "empty after restore",
    }


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("TOTP secrets decrypted: 3; failed: 0\n", (3, 0)),
        ("noise\nIntegration passwords decrypted: 1; failed: 2", (1, 2)),
        ("Traceback (most recent call last):", None),
    ],
)
def test_verify_output_is_parsed(output: str, expected: tuple[int, int] | None) -> None:
    assert restore_drill.parse_verify(output) == expected


def test_report_has_no_secret_and_states_the_result() -> None:
    report = restore_drill.Report("20261204T020000Z", "2026-12-04 08:00 UTC")
    report.record("checksums")
    report.record("TOTP secrets decrypt (0 ok)", "3 failed")
    report.counts = restore_drill.compare_counts({"core.app_user": 3}, {"core.app_user": 3})
    text = report.markdown()
    assert not report.passed
    assert "есть ошибки" in text
    assert "| TOTP secrets decrypt (0 ok) | 3 failed |" in text
    assert "| core.app_user | 3 | 3 |  |" in text
