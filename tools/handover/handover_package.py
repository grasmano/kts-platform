"""The handover package: the code and documents of one commit, without data and secrets (WP9).

The package is built from a commit of Git, never from the working tree: an untracked or ignored
file (``.env``, a dump, a key, ``docs/source-private/``) cannot get in. Before anything is written
the files of the commit pass the same checks as the review snapshot (``tools/codex_review.ps1``):

- **forbidden paths** — environment files, closed documents, data folders, keys, dumps, office
  files outside ``tests/fixtures/synthetic/``. One such path in the commit refuses the whole
  package: it must not be in Git at all;
- **secret-like content** — private keys, cloud and chat tokens, an ``age`` secret key, and in
  configuration files an assignment of a password, token or key with a value. Only paths are
  reported, never content;
- files larger than 2 MB are refused.

Internal working material is left out unless ``--include-internal`` is given (owner's decision,
D-73): the AI development process and its reviews, internal estimates and hours, the decision
log, the internal list of questions to KTS, internal analyses. The manifest names what was left
out.

The archive is reproducible: sorted entries, the time of the commit, fixed permissions. Next to it
a ``.sha256`` file; inside it ``HANDOVER_MANIFEST.txt`` with the commit, the checks and the SHA-256
of every file.

    python tools/handover/handover_package.py [--ref HEAD] [--out var/handover] [--include-internal]
"""

import argparse
import hashlib
import io
import re
import subprocess
import sys
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "kts-platform"
MAX_BYTES = 2 * 1024 * 1024

# The same rules as tools/codex_review.ps1 ($denyPath, $allowPath, $secretRx, $assignRx, $codeExt);
# the test test_rules_match_the_review_snapshot keeps them equal. PowerShell -match ignores case,
# -cmatch does not: the flags below follow that.
DENY_PATH = (
    r"(^|/)\.env($|\.(?!example$))",
    r"(^|/)docs/source-private/",
    r"(^|/)(data|uploads|exports|backups)/",
    r"(^|/)var/",
    r"(^|/)tests/realdata/",
    r"(^|/)\.(codex|vscode)/",
    r"(^|/)\.claude/settings\.local\.json$",
    r"(^|/)id_(rsa|ed25519|ecdsa)",
    r"\.(pem|key|p12|pfx|kdbx|age|env|db|sqlite|sqlite3|dump|bak)$",
)
# Spreadsheets and documents may hold customer data; synthetic ones under ALLOW_PATH are
# allowed. The exception is for these formats only: every rule of DENY_PATH holds in any folder,
# that one included (review of Gate 5: tests/fixtures/synthetic/var/... passed).
DATA_PATH = r"\.(pdf|xlsx|xlsm|xls|csv)$"
ALLOW_PATH = r"^tests/fixtures/synthetic/"
SECRET = (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"AKIA[0-9A-Z]{16}",
    r"\bsk-[A-Za-z0-9_\-]{20,}",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    r"\bxox[abprs]-[A-Za-z0-9\-]{10,}",
    r"AGE-SECRET-KEY-1[0-9A-Z]{20,}",
)
ASSIGN = (
    r"(?m)^[ \t]*(export[ \t]+)?[A-Z0-9_]*(PASSWORD|SECRET|TOKEN|API_KEY|PRIVATE_KEY|CLIENT_CODE|"
    r"""USERNAME)[A-Z0-9_]*[ \t]*[:=][ \t]*['"]?[^\s'"$<{#][^\s'"]{3,}"""
)
CODE_EXT = r"\.(py|ps1|psm1|js|mjs|ts|css|html|jinja|j2|md)$"

# Internal working material: not for the recipient unless --include-internal (owner, 04.12.2026,
# D-73): the AI development process and its reviews, internal estimates and hours, the decision
# log, the internal questions to KTS and internal analyses.
INTERNAL = (
    r"^\.claude/",
    r"^CLAUDE\.md$",
    r"^AGENTS\.md$",
    r"^docs/reviews/",
    r"^docs/HANDOFF\.md$",
    r"^docs/QUESTIONS_FOR_KTS\.md$",
    r"^docs/AI_DEVELOPMENT_WORKFLOW\.md$",
    r"^docs/AI_PROJECT_BRIEF\.md$",
    r"^docs/OPEN_QUESTIONS_TRIAGE\.md$",
    r"^docs/WORK_PLAN\.md$",
    r"^docs/DECISIONS\.md$",
    r"^docs/PROJECT_CONTEXT\.md$",
    r"^docs/analysis/",
    r"^docs/audit/",
    r"^tools/codex_review\.ps1$",
)

_deny = [re.compile(rx, re.IGNORECASE) for rx in DENY_PATH]
_allow = re.compile(ALLOW_PATH, re.IGNORECASE)
_data = re.compile(DATA_PATH, re.IGNORECASE)
_secret = [re.compile(rx, re.IGNORECASE) for rx in SECRET]
_assign = re.compile(ASSIGN)
_code = re.compile(CODE_EXT, re.IGNORECASE)
_internal = [re.compile(rx) for rx in INTERNAL]


class Refused(Exception):
    """The commit cannot be handed over; the message names paths only."""


@dataclass(frozen=True)
class Entry:
    path: str
    mode: str
    blob: str


def forbidden(path: str) -> bool:
    if any(rx.search(path) for rx in _deny):
        return True
    return bool(_data.search(path)) and not _allow.search(path)


def internal(path: str) -> bool:
    return any(rx.search(path) for rx in _internal)


# Internal estimates stay with the owner (04.12.2026, D-73): plan hours written as
# "<number> ч core" or "<number> ч всего". Checked in what the client's package hands over, from
# the commit itself, not from a working copy (review of Gate 5).
ESTIMATE = re.compile(r"\d+(?:[,.]\d+)? ч (?:core|всего)")


def with_estimates(files: Sequence[tuple[str, bytes]]) -> list[str]:
    """Paths of text files that name plan hours. Paths only, never the text."""
    return [
        path
        for path, data in files
        if b"\0" not in data and ESTIMATE.search(data.decode("utf-8", errors="replace"))
    ]


def secret_like(path: str, content: bytes) -> bool:
    if b"\0" in content:
        return False  # binary: the extension rules cover it
    text = content.decode("utf-8", errors="replace")
    if any(rx.search(text) for rx in _secret):
        return True
    return not _code.search(path) and bool(_assign.search(text))


def _git(*args: str, data: bytes | None = None) -> bytes:
    done = subprocess.run(  # noqa: S603 - fixed program, arguments from this script
        ["git", "-C", str(ROOT), *args],  # noqa: S607 - git from PATH, as in the review script
        input=data,
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", errors="replace").strip()
        raise Refused(f"git {args[0]} failed: {message}")
    return done.stdout


def commit_of(ref: str) -> tuple[str, datetime]:
    sha = _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").decode().strip()
    seconds = int(_git("show", "-s", "--format=%ct", sha).decode().strip())
    return sha, datetime.fromtimestamp(seconds, UTC)


def entries_of(sha: str) -> list[Entry]:
    found: list[Entry] = []
    for record in _git("ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0"):
        if not record:
            continue
        meta, path = record.decode("utf-8").split("\t", 1)
        mode, kind, blob = meta.split(" ")
        if kind != "blob" or mode == "120000":
            raise Refused(f"not a plain file in the commit: {path}")
        found.append(Entry(path=path, mode=mode, blob=blob))
    return sorted(found, key=lambda e: e.path)


def blobs(entries: Sequence[Entry]) -> dict[str, bytes]:
    """Read every blob with one ``git cat-file --batch``."""
    request = "".join(f"{e.blob}\n" for e in entries).encode()
    out = io.BytesIO(_git("cat-file", "--batch", data=request))
    result: dict[str, bytes] = {}
    for entry in entries:
        header = out.readline().decode().split()
        size = int(header[2])
        result[entry.path] = out.read(size)
        out.read(1)  # the newline after each object
    return result


def check(entries: Sequence[Entry], contents: dict[str, bytes]) -> None:
    blocked = [e.path for e in entries if forbidden(e.path)]
    if blocked:
        raise Refused("forbidden paths in the commit:\n  " + "\n  ".join(blocked))
    large = [e.path for e in entries if len(contents[e.path]) > MAX_BYTES]
    if large:
        raise Refused("files larger than 2 MB:\n  " + "\n  ".join(large))
    suspicious = [e.path for e in entries if secret_like(e.path, contents[e.path])]
    if suspicious:
        raise Refused("secret-like content (content not shown):\n  " + "\n  ".join(suspicious))


def manifest(
    sha: str,
    at: datetime,
    files: Iterable[tuple[str, bytes]],
    left_out: Sequence[str],
    include_internal: bool,
) -> str:
    listed = list(files)
    lines = [
        f"{NAME} handover package",
        f"commit: {sha}",
        f"commit time (UTC): {at.isoformat()}",
        f"files: {len(listed)}",
        "built from the Git commit only; checks passed: forbidden paths, secret-like content,"
        " size <= 2 MB (the rules of tools/codex_review.ps1)",
        "internal material: " + ("included" if include_internal else "left out"),
        "",
        "left out:",
        *[f"  {path}" for path in left_out],
        "",
        "sha256  path",
        *[f"{hashlib.sha256(data).hexdigest()}  {path}" for path, data in listed],
    ]
    return "\n".join(lines) + "\n"


def build(ref: str, out_dir: Path, include_internal: bool) -> Path:
    sha, at = commit_of(ref)
    entries = entries_of(sha)
    contents = blobs(entries)
    check(entries, contents)
    keep = [e for e in entries if include_internal or not internal(e.path)]
    left_out = [e.path for e in entries if not include_internal and internal(e.path)]
    files = [(e.path, contents[e.path]) for e in keep]
    if not include_internal and (named := with_estimates(files)):
        raise Refused("internal hour estimates in handed-over files:\n  " + "\n  ".join(named))
    executable = {e.path for e in keep if e.mode == "100755"}
    prefix = f"{NAME}-{sha[:12]}"
    # The internal build has its own name: it never replaces the client's package or its checksum.
    archive_name = f"{prefix}-internal" if include_internal else prefix
    stamp = at.astimezone(UTC).timetuple()[:6]
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{archive_name}.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        text = manifest(sha, at, files, left_out, include_internal)
        for path, data in [("HANDOVER_MANIFEST.txt", text.encode("utf-8")), *files]:
            info = zipfile.ZipInfo(f"{prefix}/{path}", date_time=stamp)
            info.external_attr = (0o755 if path in executable else 0o644) << 16
            # Unix on every machine: Python records the building system here, and a Windows build
            # would differ from a Linux one byte for byte (review of Gate 5).
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (out_dir / f"{archive_name}.zip.sha256").write_text(
        f"{digest}  {target.name}\n", encoding="utf-8"
    )
    return target


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="handover_package.py", description=__doc__.split("\n")[0])
    parser.add_argument("--ref", default="HEAD", help="commit or tag (default HEAD)")
    parser.add_argument("--out", default=str(ROOT / "var" / "handover"), help="output folder")
    parser.add_argument(
        "--include-internal", action="store_true", help="keep the internal working material"
    )
    args = parser.parse_args(argv)
    try:
        target = build(args.ref, Path(args.out), args.include_internal)
    except Refused as refused:
        print(f"Package refused: {refused}", file=sys.stderr)
        return 1
    print(f"written: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
