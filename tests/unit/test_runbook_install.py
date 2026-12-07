"""The first installation of docs/RUNBOOK.md §2 (review of Gate 5): root runs no file of the
release before ``find`` has found only files and folders in it. ``release.sh unpack`` does the same
on every later release (tests/unit/test_release_check.py, tests/integration/test_deploy_prod.py).

The runbook's own command is run, with its placeholders filled, ``/opt/kts`` moved into a
temporary folder and root's ownership replaced by the test user's: on a whole release it reaches
``setup.sh``; on one with a link it stops before ``chown``, the link ``/opt/kts/platform`` and
``setup.sh``. Needs sh, tar, symbolic links and the source repository: on Windows, or without
them, the run is skipped, and the skip is visible in the pytest summary.
"""

import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "RUNBOOK.md"
SH = shutil.which("sh")
TAR = shutil.which("tar")
GIT = shutil.which("git")
SETUP = "deploy/prod/server/setup.sh"


def install_command() -> str:
    """The first-install command of §2, up to ``passwd``: one chain of ``&&``."""
    runbook = RUNBOOK.read_text("utf-8")
    found = re.search(r"mkdir -p /opt/kts/releases/<тег> \\\n.*?\n   passwd", runbook, re.S)
    assert found, "RUNBOOK §2: the first-install command"
    lines = [line.removeprefix("   ") for line in found.group(0).splitlines()[:-1]]
    return "\n".join(lines) + "\n"


def test_the_first_install_checks_the_release_before_root_runs_any_of_it() -> None:
    command = install_command()
    lines = command.splitlines()
    # One chain: every step only after the one before succeeded, the last line says stop.
    assert all(line.endswith(" \\") for line in lines[:-1])
    assert all(line.startswith("  && ") for line in lines[1:-1])
    assert lines[-1].startswith("  || echo")
    check = 'others=$(find /opt/kts/releases/<тег> ! -type f ! -type d) && [ -z "$others" ]'
    order = [
        command.index("tar -xzf"),
        command.index(check),
        command.index("chown -R root:root /opt/kts"),
        command.index("ln -sfn releases/<тег> /opt/kts/platform"),
        command.index(f"sh /opt/kts/platform/{SETUP}"),
    ]
    assert order == sorted(order)


@pytest.fixture(scope="module")
def archive() -> bytes:
    if sys.platform == "win32" or not (SH and TAR and GIT and (ROOT / ".git").exists()):
        pytest.skip("needs sh, tar and symbolic links (Linux, as CI) and the source repository")
    assert GIT is not None
    return subprocess.run(
        [GIT, "-C", str(ROOT), "archive", "--format=tar", "HEAD"],
        capture_output=True,
        check=True,
        timeout=120,
    ).stdout


def install(
    tmp_path: Path, archive: bytes, spoil: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the runbook's command on a release of HEAD whose setup.sh only leaves a mark."""
    assert SH is not None and TAR is not None
    release = tmp_path / "release"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(release, filter="data")
    marks = tmp_path / "marks"
    marks.mkdir()
    (release / SETUP).write_text(f'echo setup > "{marks}/setup"\n', "utf-8")
    # What a link would lead root to: a file and a folder outside the release.
    evil = tmp_path / "evil"
    (evil / "server").mkdir(parents=True)
    for target in (evil / "setup.sh", evil / "server" / "setup.sh"):
        target.write_text(f'echo evil > "{marks}/evil"\n', "utf-8")
    if spoil == "setup.sh":
        (release / SETUP).unlink()
        os.symlink(evil / "setup.sh", release / SETUP)
    elif spoil == "folder":
        (release / SETUP).parent.rename(tmp_path / "server-moved")
        os.symlink(evil / "server", release / "deploy/prod/server")
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(
        [TAR, "-czf", str(work / "kts-t1.tar.gz"), "-C", str(release), "."],
        check=True,
        timeout=120,
    )
    base = tmp_path / "opt-kts"
    # The test user in place of root; os.getuid exists where the test runs (not on Windows).
    owner = f"{os.getuid()}:{os.getgid()}"  # type: ignore[attr-defined,unused-ignore]
    command = (
        install_command()
        .replace("/opt/kts", str(base))
        .replace("chown -R root:root", f"chown -R {owner}")
        .replace("<тег>", "t1")
        .replace("<пользователь>", "deploy")
        .replace("<файл-ключа.pub>", "key.pub")
        .replace(" [<адрес администратора>]", "")
    )
    done = subprocess.run(
        [SH, "-c", command],
        cwd=work,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    return done, base


def test_a_whole_release_reaches_setup(tmp_path: Path, archive: bytes) -> None:
    done, base = install(tmp_path, archive, "")
    assert "СТОП" not in done.stdout, done.stdout + done.stderr
    assert (tmp_path / "marks" / "setup").exists()
    assert os.readlink(base / "platform") == "releases/t1"


@pytest.mark.parametrize("spoil", ["setup.sh", "folder"])
def test_a_link_in_the_release_stops_before_setup(
    tmp_path: Path, archive: bytes, spoil: str
) -> None:
    done, base = install(tmp_path, archive, spoil)
    assert "СТОП" in done.stdout and "deploy/prod/server" in done.stdout
    assert list((tmp_path / "marks").iterdir()) == []
    assert not (base / "platform").is_symlink()
