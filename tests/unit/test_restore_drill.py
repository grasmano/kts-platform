"""Pure parts of the restore drill (deploy/prod/restore_drill.py; SECURITY_BASELINE §14, §6.1).

The drill itself ran on the local staging (Gate 5, slice 2) and runs in CI (job prod-stack): a
copy made before the rotation of both keys is restored with the key versions of its manifest.
"""

import hashlib
import json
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


def _copy(folder: Path, data: dict[str, bytes] | None = None) -> dict[str, object]:
    """A synthetic copy: the two encrypted files, SHA256SUMS and the manifest that matches."""
    data = data or {"db.dump.age": b"one", "uploads.tar.age": b"two"}
    for name, content in data.items():
        (folder / name).write_bytes(content)
    digests = {name: hashlib.sha256(content).hexdigest() for name, content in data.items()}
    (folder / "SHA256SUMS").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in digests.items()), "utf-8"
    )
    manifest: dict[str, object] = {"files": digests, "row_counts": {"core.app_user": 1}}
    (folder / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    return manifest


def test_checksums_find_a_changed_file(tmp_path: Path) -> None:
    manifest = _copy(tmp_path)
    assert restore_drill.checksum_problems(tmp_path, manifest) == []
    (tmp_path / "uploads.tar.age").write_bytes(b"changed")
    assert restore_drill.checksum_problems(tmp_path, manifest) == [
        "uploads.tar.age: checksum differs"
    ]


def test_an_empty_or_partial_checksum_list_is_a_problem(tmp_path: Path) -> None:
    """Review of Gate 5: an empty SHA256SUMS used to pass."""
    manifest = _copy(tmp_path)
    (tmp_path / "SHA256SUMS").write_text("", "utf-8")
    problems = restore_drill.checksum_problems(tmp_path, manifest)
    assert problems and "SHA256SUMS lists []" in problems[0]
    _copy(tmp_path)
    lines = (tmp_path / "SHA256SUMS").read_text("utf-8").splitlines()
    (tmp_path / "SHA256SUMS").write_text(lines[0] + "\n", "utf-8")
    assert restore_drill.checksum_problems(tmp_path, manifest)


def test_the_manifest_and_the_checksum_list_must_agree(tmp_path: Path) -> None:
    manifest = _copy(tmp_path)
    other = {**manifest, "files": {"db.dump.age": "0" * 64, "uploads.tar.age": "1" * 64}}
    assert restore_drill.checksum_problems(tmp_path, other) == [
        "the manifest's checksums differ from SHA256SUMS"
    ]


def test_a_repeated_or_extra_entry_is_a_problem(tmp_path: Path) -> None:
    """Review of Gate 5: a second, contradicting line for a file overwrote the first, and an
    extra file in the manifest passed."""
    manifest = _copy(tmp_path)
    lines = (tmp_path / "SHA256SUMS").read_text("utf-8").splitlines()
    (tmp_path / "SHA256SUMS").write_text(
        f"{'0' * 64}  db.dump.age\n" + "\n".join(lines) + "\n", "utf-8"
    )
    assert restore_drill.checksum_problems(tmp_path, manifest) == [
        "SHA256SUMS lists db.dump.age more than once"
    ]
    _copy(tmp_path)
    files = manifest["files"]
    assert isinstance(files, dict)
    extra = {**manifest, "files": {**files, "exports.tar.age": "2" * 64}}
    assert restore_drill.checksum_problems(tmp_path, extra) == [
        "the manifest's files are not exactly ['db.dump.age', 'uploads.tar.age']"
    ]


def test_a_damaged_copy_is_never_restored(tmp_path: Path) -> None:
    """The drill stops before decrypting: no Docker is needed to see it (--check-only too)."""
    _copy(tmp_path)
    (tmp_path / "db.dump.age").write_bytes(b"changed")
    report = restore_drill.Report(tmp_path.name, "now")
    assert restore_drill.check_copy(tmp_path, report) is None
    assert not report.passed
    assert restore_drill.main(["--copy", str(tmp_path), "--check-only"]) == 1
    _copy(tmp_path)
    assert restore_drill.main(["--copy", str(tmp_path), "--check-only"]) == 0


def test_a_copy_without_row_counts_is_refused(tmp_path: Path) -> None:
    manifest = _copy(tmp_path)
    del manifest["row_counts"]
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    report = restore_drill.Report(tmp_path.name, "now")
    assert restore_drill.check_copy(tmp_path, report) is None
    assert report.checks[-1] == (
        "row counts in the manifest",
        "missing: nothing to compare the restore with",
    )


def test_row_counts_must_match_exactly() -> None:
    """The backup counts rows in the snapshot of its dump: any loss is a failure, also 10 000 rows
    down to one (review of Gate 5)."""
    rows = restore_drill.compare_counts(
        {"core.app_user": 3, "core.audit_log": 10000, "erply.sync_run": 5, "core.role": 4},
        {"core.app_user": 3, "core.audit_log": 1, "erply.sync_run": 0, "core.new": 1},
    )
    problems = {row.table: row.problem for row in rows}
    assert problems == {
        "core.app_user": "",
        "core.audit_log": "rows differ",
        "core.new": "not in the manifest",
        "core.role": "missing after restore",
        "erply.sync_run": "rows differ",
    }


def test_stored_files_are_checked_by_name_and_content() -> None:
    good, lost, changed = "a" * 64, "b" * 64, "c" * 64
    listing = (
        f"{good}  logistics_audit/files/{good}.xlsx\n"
        f"{'d' * 64}  logistics_audit/files/{changed}.xlsx\n"
    )
    assert restore_drill.stored_file_problems([good, lost, changed], listing) == [
        f"{lost[:12]}… missing",
        f"{changed[:12]}… content differs",
    ]
    assert restore_drill.stored_file_problems([good], listing) == []


def test_the_manifest_counts_the_stored_files_of_the_database() -> None:
    """Review of Gate 5: a manifest with a wrong count passed every check."""
    sha = ["a" * 64]
    assert restore_drill.stored_count_problem({"stored_files": 1}, sha) == ""
    assert restore_drill.stored_count_problem({"stored_files": 0}, sha) == (
        "the manifest counts 0, the database 1"
    )
    for manifest in ({}, {"stored_files": "1"}, {"stored_files": True}):
        assert restore_drill.stored_count_problem(manifest, sha) == (
            "the manifest has no count of stored files"
        )


def test_a_stored_file_counts_only_at_its_own_path() -> None:
    """Review of Gate 5: the right content in another folder passed. The application reads
    logistics_audit/files/<sha256>.xlsx and nothing else."""
    sha = "a" * 64
    elsewhere = f"{sha}  logistics_audit/files/other/{sha}.xlsx\n"
    assert restore_drill.stored_file_problems([sha], elsewhere) == [f"{sha[:12]}… missing"]
    dotted = f"{sha}  ./logistics_audit/files/{sha}.xlsx\n"
    assert restore_drill.stored_file_problems([sha], dotted) == []


def test_a_failed_step_never_carries_the_database_text(capsys: pytest.CaptureFixture[str]) -> None:
    """PostgreSQL may quote a row's value in its message; the report goes to the journal."""
    leak = b"ERROR: duplicate key\nDETAIL: Key (login)=(anna.k) already exists."
    error = restore_drill._failed("database restore", "exit 0 and 1", leak)
    assert "anna.k" not in str(error) and "database restore failed" in str(error)
    assert capsys.readouterr().err == ""  # not even on screen without --verbose
    restore_drill.VERBOSE = True
    try:
        restore_drill._failed("database restore", "exit 0 and 1", leak)
    finally:
        restore_drill.VERBOSE = False
    assert "anna.k" in capsys.readouterr().err  # on screen only, with a warning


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


def test_serve_keeps_the_application_on_the_internal_network() -> None:
    """--serve publishes only a forwarder that holds no data; the restored application and its
    database stay on the internal network, with no route out (review of Gate 5)."""
    source = Path(restore_drill.__file__).read_text("utf-8")
    assert 'docker("network", "create", "--internal", net)' in source
    published = [line for line in source.splitlines() if '"-p",' in line]
    assert len(published) == 1 and "127.0.0.1:" in published[0]
    forwarder = source[source.rindex("docker(", 0, source.index(published[0])) :]
    forwarder = forwarder[: forwarder.index("# fmt: skip")]
    assert '"--network", serve_net' in forwarder and "FORWARDER" in forwarder
    assert 'docker("network", "connect", net, forward)' in source
    web = source.index('"--name", web, "--network", net,')
    assert source.index('docker("network", "create", serve_net)') > web
    # The forwarder only passes bytes: no files, no environment of the application.
    assert "open(" not in restore_drill.FORWARDER and "environ" not in restore_drill.FORWARDER
