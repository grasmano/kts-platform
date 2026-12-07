"""deploy/prod/server/release_check.sh on a whole release and on incomplete ones (review of Gate
5): setup.sh runs it before it changes SSH, release.sh before a release is unpacked into place.
Runs the script with sh; without sh the tests are skipped, and the skip is visible in the pytest
summary."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "prod" / "server" / "release_check.sh"
SH = shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None, reason="sh is not installed")


def listed(name: str) -> list[str]:
    """The paths of one list of the script (a double-quoted variable)."""
    match = re.search(rf'^{name}="([^"]*)"', SCRIPT.read_text("utf-8"), re.MULTILINE)
    assert match, name
    return match.group(1).split()


def release(tmp_path: Path) -> Path:
    """A release with exactly what the script asks for, taken from this repository."""
    target = tmp_path / "release"
    for path in listed("scripts") + listed("build") + listed("other"):
        (target / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target / path)
    for folder in listed("folders"):
        (target / folder).mkdir(parents=True, exist_ok=True)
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


def test_the_repository_and_a_whole_release_pass(tmp_path: Path) -> None:
    assert check(ROOT).returncode == 0
    assert check(release(tmp_path)).returncode == 0


@pytest.mark.parametrize(
    ("missing", "message"),
    [
        ("requirements.lock", "release: requirements.lock is missing"),
        ("compose.prod.yml", "release: compose.prod.yml is missing"),
        ("deploy/prod/caddy/Caddyfile", "release: deploy/prod/caddy/Caddyfile is missing"),
        ("deploy/prod/server/report.sh", "release: deploy/prod/server/report.sh is missing"),
        ("migrations/versions", "release: folder migrations/versions is missing"),
    ],
)
def test_an_incomplete_release_is_refused(tmp_path: Path, missing: str, message: str) -> None:
    target = release(tmp_path)
    gone = target / missing
    if gone.is_dir():
        shutil.rmtree(gone)
    else:
        gone.unlink()
    done = check(target)
    assert done.returncode == 1 and message in done.stderr
    assert "is not a whole release" in done.stderr


def test_a_script_that_does_not_parse_is_refused(tmp_path: Path) -> None:
    target = release(tmp_path)
    (target / "deploy/prod/server/disk-check.sh").write_text("if then fi (\n", "utf-8")
    done = check(target)
    assert done.returncode == 1
    assert "deploy/prod/server/disk-check.sh does not parse" in done.stderr
