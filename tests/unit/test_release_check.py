"""deploy/prod/server/release_check.sh on a whole release and on incomplete ones (review of Gate
5): setup.sh runs it before it changes SSH, release.sh before a release is unpacked into place.

The whole release is the real thing: ``git archive HEAD``, as the runbook makes it. Each incomplete
one is that release with one required file or folder taken out. Runs the script with sh; without
sh or outside the repository the tests are skipped, and the skip is visible in the pytest summary.
"""

import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "prod" / "server" / "release_check.sh"
SH = shutil.which("sh")
GIT = shutil.which("git")

pytestmark = [
    pytest.mark.skipif(SH is None, reason="sh is not installed"),
    pytest.mark.skipif(
        GIT is None or not (ROOT / ".git").exists(), reason="needs the source repository"
    ),
]


@pytest.fixture(scope="module")
def archive() -> bytes:
    assert GIT is not None
    return subprocess.run(  # noqa: S603 - git with fixed arguments
        [GIT, "-C", str(ROOT), "archive", "--format=tar", "HEAD"],
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout


def release(tmp_path: Path, archive: bytes) -> Path:
    target = tmp_path / "release"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(target, filter="data")
    return target


def check(folder: Path) -> subprocess.CompletedProcess[str]:
    assert SH is not None
    return subprocess.run(  # noqa: S603 - sh with the script and a test folder
        [SH, str(SCRIPT), str(folder)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )


def test_the_release_of_head_passes(tmp_path: Path, archive: bytes) -> None:
    assert check(release(tmp_path, archive)).returncode == 0


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ("requirements.lock", "release: requirements.lock is missing"),
        ("compose.prod.yml", "release: compose.prod.yml is missing"),
        # The modules compose.prod.yml starts, their folder kept (review of Gate 5).
        ("app/cli.py", "release: app/cli.py is missing"),
        ("app/worker.py", "release: app/worker.py is missing"),
        ("app/main.py", "release: app/main.py is missing"),
        ("deploy/prod/caddy/Caddyfile", "release: deploy/prod/caddy/Caddyfile is missing"),
        ("deploy/prod/server/report.sh", "release: deploy/prod/server/report.sh is missing"),
        ("migrations/versions", "release: folder migrations/versions is missing"),
    ],
)
def test_an_incomplete_release_is_refused(
    tmp_path: Path, archive: bytes, missing: str, message: str
) -> None:
    target = release(tmp_path, archive)
    gone = target / missing
    if gone.is_dir():
        shutil.rmtree(gone)
    else:
        gone.unlink()
    done = check(target)
    assert done.returncode == 1 and message in done.stderr
    assert "is not a whole release" in done.stderr


def test_a_release_without_migrations_is_refused(tmp_path: Path, archive: bytes) -> None:
    target = release(tmp_path, archive)
    for migration in (target / "migrations" / "versions").glob("*.py"):
        migration.unlink()
    done = check(target)
    assert done.returncode == 1
    assert "release: migrations/versions holds no migration" in done.stderr


def test_a_script_that_does_not_parse_is_refused(tmp_path: Path, archive: bytes) -> None:
    target = release(tmp_path, archive)
    (target / "deploy/prod/server/disk-check.sh").write_text("if then fi (\n", "utf-8")
    done = check(target)
    assert done.returncode == 1
    assert "deploy/prod/server/disk-check.sh does not parse" in done.stderr


def test_a_folder_named_as_a_migration_is_no_migration(tmp_path: Path, archive: bytes) -> None:
    """Review of Gate 5: `ls versions/*.py` passed a folder of that name."""
    target = release(tmp_path, archive)
    for migration in (target / "migrations" / "versions").glob("*.py"):
        migration.unlink()
        migration.mkdir()
    done = check(target)
    assert done.returncode == 1
    assert "release: migrations/versions holds no migration" in done.stderr


def link_or_skip(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("this system makes no symbolic links for this user")


@pytest.mark.parametrize(
    "inside", ["deploy/prod/server/release_check.sh", "deploy/prod/server/report.sh"]
)
def test_a_link_inside_the_release_is_refused(tmp_path: Path, archive: bytes, inside: str) -> None:
    """Review of Gate 5: root would run what the link points to, outside the checked tree."""
    target = release(tmp_path, archive)
    outside = tmp_path / "outside.sh"
    outside.write_bytes((target / inside).read_bytes())
    (target / inside).unlink()
    link_or_skip(target / inside, outside)
    done = check(target)
    assert done.returncode == 1
    assert "release: more than files and folders" in done.stderr
