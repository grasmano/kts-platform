"""The first installation of docs/RUNBOOK.md §2 (review of Gate 5): root runs no file of the
release before ``find`` has found only files and folders in it, and runs ``setup.sh`` only through
the link to that very release. ``release.sh unpack`` does the same on every later release
(tests/unit/test_release_check.py, tests/integration/test_deploy_prod.py).

The runbook's own commands are run, with their placeholders filled, ``/opt/kts`` moved into a
temporary folder and root's ownership replaced by the test user's. A whole release reaches
``setup.sh``; a release with a link, or a server where ``/opt/kts/platform`` is already a folder,
stops with «СТОП» before ``setup.sh``; a ``setup.sh`` that fails says «СБОЙ НАСТРОЙКИ», not
«СТОП» (the two call for different actions). Needs sh, tar, symbolic links and the source
repository: on Windows, or without them, the runs are skipped, and the skip is visible in the
pytest summary.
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
STOP = "СТОП: архив не прошёл проверку"
FAILED = "СБОЙ НАСТРОЙКИ"


def install_commands() -> str:
    """The two commands of §2 that unpack, check and set up, as the administrator copies them."""
    runbook = RUNBOOK.read_text("utf-8")
    found = re.search(r"   checked=no others=\n.*?\n   ```\n", runbook, re.S)
    assert found, "RUNBOOK §2: the first-install commands"
    lines = [line.removeprefix("   ") for line in found.group(0).splitlines()[:-1]]
    return "\n".join(lines) + "\n"


def test_the_first_install_checks_the_release_before_root_runs_any_of_it() -> None:
    commands = install_commands()
    lines = commands.splitlines()
    # The state of an earlier attempt in the same shell is reset first.
    assert lines[0] == "checked=no others="
    # The check: one chain, every step only after the one before succeeded.
    check = lines[1 : lines.index('[ "$checked" = yes ] \\')]
    assert all(line.endswith(" \\") for line in check[:-1])
    assert all(line.startswith("  && ") for line in check[1:-1])
    assert check[-1].startswith(f'  || echo "{STOP}')
    found = 'others=$(find /opt/kts/releases/<тег> ! -type f ! -type d) && [ -z "$others" ]'
    order = [
        commands.index("tar -xzf"),
        commands.index(found),
        commands.index("chown -R root:root /opt/kts"),
        # -T: never a link inside an existing folder /opt/kts/platform (review of Gate 5).
        commands.index("ln -sfnT releases/<тег> /opt/kts/platform"),
        commands.index("&& checked=yes"),
        commands.index(STOP),
        commands.index('[ "$checked" = yes ]'),
        commands.index(f"sh /opt/kts/platform/{SETUP}"),
        commands.index(FAILED),
    ]
    assert order == sorted(order)
    assert "ln -sfn " not in commands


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
    tmp_path: Path, archive: bytes, spoil: str = "", before: str = ""
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the runbook's commands on a release of HEAD whose setup.sh only leaves a mark."""
    assert SH is not None and TAR is not None
    release = tmp_path / "release"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(release, filter="data")
    marks = tmp_path / "marks"
    marks.mkdir()
    setup = f'echo setup > "{marks}/setup"\n'
    (release / SETUP).write_text(setup + ("exit 1\n" if spoil == "failing" else ""), "utf-8")
    # What root must never run: a file and a folder outside the release, an older setup.sh.
    evil = f'echo evil > "{marks}/evil"\n'
    outside = tmp_path / "evil"
    (outside / "server").mkdir(parents=True)
    for target in (outside / "setup.sh", outside / "server" / "setup.sh"):
        target.write_text(evil, "utf-8")
    base = tmp_path / "opt-kts"
    if spoil in ("setup.sh", "stale"):
        (release / SETUP).unlink()
        os.symlink(outside / "setup.sh", release / SETUP)
    elif spoil == "folder":
        (release / SETUP).parent.rename(tmp_path / "server-moved")
        os.symlink(outside / "server", release / "deploy/prod/server")
    elif spoil == "platform":
        # /opt/kts/platform already a folder, with an older setup.sh in it.
        (base / "platform" / SETUP).parent.mkdir(parents=True)
        (base / "platform" / SETUP).write_text(evil, "utf-8")
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(
        [TAR, "-czf", str(work / "kts-t1.tar.gz"), "-C", str(release), "."],
        check=True,
        timeout=120,
    )
    # The test user in place of root; os.getuid exists where the test runs (not on Windows).
    owner = f"{os.getuid()}:{os.getgid()}"  # type: ignore[attr-defined,unused-ignore]
    commands = (
        install_commands()
        .replace("/opt/kts", str(base))
        .replace("chown -R root:root", f"chown -R {owner}")
        .replace("<тег>", "t1")
        .replace("<пользователь>", "deploy")
        .replace("<файл-ключа.pub>", "key.pub")
        .replace(" [<адрес администратора>]", "")
    )
    done = subprocess.run(
        [SH, "-c", before + commands],
        cwd=work,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )
    return done, base


def marks(tmp_path: Path) -> list[str]:
    return sorted(path.name for path in (tmp_path / "marks").iterdir())


def test_a_whole_release_reaches_setup(tmp_path: Path, archive: bytes) -> None:
    done, base = install(tmp_path, archive)
    assert STOP not in done.stdout and FAILED not in done.stdout, done.stdout + done.stderr
    assert marks(tmp_path) == ["setup"]
    assert os.readlink(base / "platform") == "releases/t1"


@pytest.mark.parametrize("spoil", ["setup.sh", "folder", "platform"])
def test_a_link_or_an_old_folder_stops_before_setup(
    tmp_path: Path, archive: bytes, spoil: str
) -> None:
    """A link inside the release, or /opt/kts/platform already a folder: ln -sfn would have put
    the link inside it, and root would have run the older setup.sh there (review of Gate 5)."""
    done, base = install(tmp_path, archive, spoil)
    assert STOP in done.stdout and FAILED not in done.stdout, done.stdout + done.stderr
    assert marks(tmp_path) == []
    assert not (base / "platform").is_symlink()
    assert not (base / "platform" / "t1").is_symlink()  # also a dangling one


def test_an_earlier_attempt_in_the_same_shell_counts_for_nothing(
    tmp_path: Path, archive: bytes
) -> None:
    done, _ = install(tmp_path, archive, "stale", before="checked=yes\n")
    assert STOP in done.stdout
    assert marks(tmp_path) == []


def test_a_failing_setup_is_told_apart_from_a_refused_archive(
    tmp_path: Path, archive: bytes
) -> None:
    """Review of Gate 5: after setup.sh has started, the server may have changed already, and the
    release must not be removed; «СТОП» would say the opposite."""
    done, base = install(tmp_path, archive, "failing")
    assert FAILED in done.stdout and STOP not in done.stdout, done.stdout + done.stderr
    assert marks(tmp_path) == ["setup"]
    assert os.readlink(base / "platform") == "releases/t1"
