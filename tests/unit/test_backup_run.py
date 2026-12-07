"""backup.sh end to end with stand-in tools (review of Gate 5): psql answers the session of the
snapshot, pg_dump writes a dump (or not), pg_restore reads its table of contents, age and rclone
record what they are given. The checks of the script itself run for real: the dump read back
before the copy counts, the stored files, the destination, the order of the steps. The real tools
run in CI (tools/ci/backup_drill.sh, tools/ci/write_only_s3.sh). Without sh the tests are skipped,
and the skip is visible in the pytest summary."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "prod" / "backup" / "backup.sh"
SH = shutil.which("sh")
RECIPIENT = "age1" + "q" * 58
SHA = "a" * 64

pytestmark = pytest.mark.skipif(SH is None, reason="sh is not installed")

FAKES = {
    # The psql session of backup.sh: commands on stdin, \o switches the output file.
    "psql": r"""#!/bin/sh
out=-
say() { if [ "$out" = - ]; then printf '%s\n' "$1"; else printf '%s\n' "$1" > "$out"; fi; }
while IFS= read -r line; do
  case $line in
    *pg_export_snapshot*) say "snapshot=00000003-0000001B-1" ;;
    '\o '*) out=${line#'\o '} ;;
    '\o') out=- ;;
    "SELECT 'logistics_audit/files/'"*)
      if [ -n "${FAKE_STORED:-}" ]; then say "$FAKE_STORED"; else : > "$out"; fi ;;
    'SELECT json_build_object('*) say '{"stand_in": true}' ;;
  esac
done
""",
    # Reads only the head of its input, as the real one reads the table of contents.
    "pg_restore": r"""#!/bin/sh
[ "$1" = --list ] || exit 2
head=$(head -c 5)
[ "$head" = PGDMP ]
""",
    "age": r"""#!/bin/sh
while [ $# -gt 0 ]; do
  case $1 in --output) out=$2; shift ;; esac
  shift
done
cat > "$out"
""",
    # Records its arguments and, for SFTP, the pinned host key it was given; refuses mkdir on
    # FAKE_REFUSE, as a server with another key or a wrong password does.
    "rclone": r"""#!/bin/sh
printf '%s\n' "$*" >> "$FAKE_LOG"
if [ -n "${RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE:-}" ]; then
  printf 'known_hosts: %s\n' "$(cat "$RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE")" >> "$FAKE_LOG"
fi
[ "$1" = mkdir ] && [ -n "${FAKE_REFUSE:-}" ] && exit 1
exit 0
""",
    # pg_dump leaves a mark, so a test sees whether anything was dumped.
    "pg_dump": r"""#!/bin/sh
echo dumped >> "$FAKE_LOG.dump"
case ${FAKE_DUMP:-good} in
  good) printf 'PGDMP stand-in dump\n' ;;
  unreadable) printf 'not a dump\n' ;;
  failing) exit 3 ;;
esac
""",
}


def tools(folder: Path) -> Path:
    bin_dir = folder / "bin"
    bin_dir.mkdir()
    for name, text in FAKES.items():
        tool = bin_dir / name
        tool.write_text(text, "utf-8", newline="\n")
        tool.chmod(0o755)
    return bin_dir


def run(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    assert SH is not None
    bin_dir = tools(tmp_path)
    backups = tmp_path / "backups"
    data = tmp_path / "data"
    backups.mkdir(exist_ok=True)
    (data / "logistics_audit" / "files").mkdir(parents=True, exist_ok=True)
    base = {k: v for k, v in os.environ.items() if not k.startswith(("KTS_", "RCLONE_", "PG"))}
    base.update(
        PATH=f"{bin_dir}{os.pathsep}{base['PATH']}",
        KTS_BACKUP_AGE_RECIPIENT=RECIPIENT,
        KTS_BACKUP_DIR=str(backups),
        KTS_BACKUP_DATA_DIR=str(data),
        KTS_BACKUP_REMOTE="offsite:kts",
        RCLONE_CONFIG_OFFSITE_TYPE="s3",
        FAKE_LOG=str(tmp_path / "rclone.log"),
    )
    return subprocess.run(
        [SH, str(SCRIPT)],
        env={**base, **env},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )


def copies(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "backups").iterdir())


def test_a_copy_is_made_and_sent_without_reading_the_destination(tmp_path: Path) -> None:
    stored = tmp_path / "data" / "logistics_audit" / "files" / f"{SHA}.xlsx"
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"stand-in")
    done = run(tmp_path, FAKE_STORED=f"logistics_audit/files/{SHA}.xlsx")
    assert done.returncode == 0, done.stderr
    [copy] = copies(tmp_path)
    assert sorted(p.name for p in copy.iterdir()) == [
        "SHA256SUMS", "db.dump.age", "manifest.json", "uploads.tar.age",
    ]  # fmt: skip
    assert (copy / "db.dump.age").read_bytes() == b"PGDMP stand-in dump\n"
    sent = (tmp_path / "rclone.log").read_text("utf-8").split()
    assert sent[:5] == [
        "copy", "--no-check-dest", "--s3-no-check-bucket", "--s3-no-head", "--s3-no-head-object",
    ]  # fmt: skip
    # The trailing "/": rclone takes the path for a folder without a HEAD on it.
    assert sent[6] == f"offsite:kts/{copy.name}/" and len(sent) == 7
    assert "stored files 1" in done.stdout


@pytest.mark.parametrize(
    ("dump", "message"),
    [
        ("unreadable", "the dump does not read back"),
        ("failing", "pg_dump failed"),
    ],
)
def test_a_dump_that_does_not_read_back_is_no_copy(tmp_path: Path, dump: str, message: str) -> None:
    """pg_restore --list reads the stream on its way into age (SECURITY_BASELINE §14)."""
    done = run(tmp_path, FAKE_DUMP=dump)
    assert done.returncode == 1 and message in done.stderr
    assert copies(tmp_path) == []  # nothing left behind, not even the unfinished folder
    assert not (tmp_path / "rclone.log").exists()


def test_a_stored_file_missing_from_the_archive_fails_the_copy(tmp_path: Path) -> None:
    done = run(tmp_path, FAKE_STORED=f"logistics_audit/files/{SHA}.xlsx")
    assert done.returncode == 1
    assert "1 stored file(s) of the database are not in the uploads archive" in done.stderr
    assert copies(tmp_path) == []


@pytest.mark.parametrize(
    "env",
    [
        {"KTS_BACKUP_REMOTE": "/backups/elsewhere"},  # a folder on this server
        {"KTS_BACKUP_REMOTE": "local:/srv"},
        {"KTS_BACKUP_REMOTE": "offsite:kts", "RCLONE_CONFIG_OFFSITE_TYPE": "local"},
        {"KTS_BACKUP_REMOTE": "offsite:kts", "RCLONE_CONFIG_OFFSITE_TYPE": ""},
    ],
)
def test_only_the_external_storage_counts_as_a_destination(
    tmp_path: Path, env: dict[str, str]
) -> None:
    done = run(tmp_path, **env)
    assert done.returncode == 1 and "KTS_BACKUP_REMOTE must be offsite:" in done.stderr
    assert copies(tmp_path) == []


SFTP_KEY = "[u1.example.test]:23 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43


def test_an_sftp_storage_is_reached_before_anything_is_dumped(tmp_path: Path) -> None:
    """Review of Gate 5: rclone's SSH library checks the pinned key in full (a point off its curve
    passes any format check), so the storage is reached first, with that key."""
    sftp = {"RCLONE_CONFIG_OFFSITE_TYPE": "sftp", "KTS_OFFSITE_KNOWN_HOSTS": SFTP_KEY}
    done = run(tmp_path, **sftp)
    assert done.returncode == 0, done.stderr
    [copy] = copies(tmp_path)
    calls = (tmp_path / "rclone.log").read_text("utf-8").splitlines()
    assert calls[0] == f"mkdir offsite:kts/{copy.name}"
    assert calls[1] == f"known_hosts: {SFTP_KEY}"
    assert calls[2].startswith("copy ") and calls[3] == f"known_hosts: {SFTP_KEY}"


def test_a_refused_sftp_connection_dumps_nothing(tmp_path: Path) -> None:
    """The order only: the fake refuses whatever the key. The real rclone refusing a key off its
    curve, with nothing dumped, runs in CI (tools/ci/sftp_host_key.sh, review of Gate 5)."""
    sftp = {"RCLONE_CONFIG_OFFSITE_TYPE": "sftp", "KTS_OFFSITE_KNOWN_HOSTS": SFTP_KEY}
    done = run(tmp_path, FAKE_REFUSE="1", **sftp)
    assert done.returncode == 1
    assert "the external storage refused the connection" in done.stderr
    assert copies(tmp_path) == []
    assert not (tmp_path / "rclone.log.dump").exists()  # pg_dump never ran
    calls = (tmp_path / "rclone.log").read_text("utf-8").splitlines()
    assert [c for c in calls if not c.startswith("known_hosts")] == [calls[0]]
    assert calls[0].startswith("mkdir ")
