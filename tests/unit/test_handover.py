"""The handover package and the data schema documents (WP9, Gate 5 slice 6).

- ``tools/handover/handover_package.py``: the package is built from a commit, with the forbidden
  path and secret rules of the review snapshot (``tools/codex_review.ps1``);
- ``tools/handover/schema_doc.py``: ``docs/DATA_SCHEMA_TABLES.md`` matches the models, and the
  overview ``docs/DATA_SCHEMA.md`` describes every table.
"""

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools" / "handover"))
import handover_package as package
import schema_doc

ROOT = Path(__file__).resolve().parents[2]


def _ps_array(script: str, name: str) -> list[str]:
    """The single-quoted strings of ``$name = @( ... )`` in a PowerShell script."""
    block = re.search(rf"\${name} = @\((.*?)\n\)", script, re.S)
    assert block, name
    return [s.replace("''", "'") for s in re.findall(r"'((?:[^']|'')*)'", block.group(1))]


def _ps_string(script: str, name: str) -> str:
    match = re.search(rf"^\${name} = '((?:[^']|'')*)'", script, re.M)
    assert match, name
    return match.group(1).replace("''", "'")


def test_rules_match_the_review_snapshot() -> None:
    script = (ROOT / "tools" / "codex_review.ps1").read_text(encoding="utf-8")
    assert list(package.DENY_PATH) == _ps_array(script, "denyPath")
    assert list(package.SECRET) == _ps_array(script, "secretRx")
    assert package.ALLOW_PATH == _ps_string(script, "allowPath")
    assert package.ASSIGN == _ps_string(script, "assignRx")
    assert package.CODE_EXT == _ps_string(script, "codeExt")
    assert f"'{package.ALWAYS_DENY}'" in script


@pytest.mark.parametrize(
    ("path", "refused"),
    [
        (".env", True),
        ("deploy/.env.prod", True),
        (".env.example", False),
        ("deploy/prod/platform.env.example", False),
        ("docs/source-private/spec.md", True),
        ("var/backups/x.txt", True),
        ("uploads/a.txt", True),
        ("tests/realdata/a.json", True),
        (".codex/review.lock", True),
        (".claude/settings.local.json", True),
        ("keys/id_ed25519.pub", True),
        ("deploy/server.KEY", True),
        ("report.PDF", True),
        ("docs/invoice.xlsx", True),
        ("tests/fixtures/synthetic/invoice.xlsx", False),
        ("tests/fixtures/synthetic/leak.pem", True),
        ("app/main.py", False),
    ],
)
def test_forbidden_paths(path: str, refused: bool) -> None:
    assert package.forbidden(path) is refused


@pytest.mark.parametrize(
    ("path", "content", "suspicious"),
    [
        ("a.md", "-----BEGIN OPENSSH " + "PRIVATE KEY-----", True),  # split: no key in Git
        ("a.py", "key = 'AKIA" + "A" * 16 + "'", True),
        ("a.txt", "AGE-SECRET-KEY-1" + "Q" * 30, True),
        ("deploy/x.env.example", "KTS_DB_PASSWORD=" + "realvalue", True),
        ("deploy/x.env.example", "KTS_DB_PASSWORD=", False),
        ("deploy/x.env.example", "KTS_DB_PASSWORD=<set on the server>", False),
        ("deploy/x.env.example", "KTS_DB_PASSWORD=${FROM_ENV}", False),
        ("app/x.py", "KTS_DB_PASSWORD=" + "realvalue", False),
        ("a.bin", "\0KTS_DB_PASSWORD=" + "realvalue", False),
    ],
)
def test_secret_like_content(path: str, content: str, suspicious: bool) -> None:
    assert package.secret_like(path, content.encode()) is suspicious


def test_internal_material_is_named() -> None:
    assert package.internal("docs/reviews/2026-11-24-gate0-main.md")
    assert package.internal("docs/HANDOFF.md")
    assert package.internal(".claude/review-prompts/codex-gate-review.md")
    # Internal estimates and hours, the decision log (owner, 04.12.2026).
    for path in (
        "docs/WORK_PLAN.md",
        "docs/DECISIONS.md",
        "docs/PROJECT_CONTEXT.md",
        "docs/AI_PROJECT_BRIEF.md",
        "AGENTS.md",
        "docs/analysis/x.md",
    ):
        assert package.internal(path), path
    assert not package.internal("docs/RUNBOOK.md")
    assert not package.internal("docs/SCOPE_V1.md")
    assert not package.internal("docs/guides/supply-planner-user.md")


def test_a_bad_commit_is_refused_by_path_only() -> None:
    entries = [package.Entry("deploy/.env", "100644", "0"), package.Entry("ok.py", "100644", "1")]
    secret = b"AGE-SECRET-KEY-1" + b"Q" * 30
    with pytest.raises(package.Refused, match=r"deploy/\.env"):
        package.check(entries, {"deploy/.env": b"x", "ok.py": b"x"})
    entries = [package.Entry("conf.txt", "100644", "0")]
    with pytest.raises(package.Refused, match=r"conf\.txt") as refused:
        package.check(entries, {"conf.txt": secret})
    assert "QQQQ" not in str(refused.value)
    with pytest.raises(package.Refused, match="2 MB"):
        package.check(entries, {"conf.txt": b"x" * (package.MAX_BYTES + 1)})


def _head() -> str:
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_the_package_of_head_is_clean_and_reproducible(tmp_path: Path) -> None:
    first = package.build("HEAD", tmp_path / "one", include_internal=False)
    second = package.build("HEAD", tmp_path / "two", include_internal=False)
    assert first.read_bytes() == second.read_bytes()
    sha = _head()
    assert first.name == f"kts-platform-{sha[:12]}.zip"
    with zipfile.ZipFile(first) as archive:
        names = [n.split("/", 1)[1] for n in archive.namelist()]
        manifest = archive.read(f"kts-platform-{sha[:12]}/HANDOVER_MANIFEST.txt").decode()
    assert f"commit: {sha}" in manifest
    assert "app/main.py" in names
    assert not [n for n in names if package.forbidden(n) or package.internal(n)]
    assert "docs/HANDOFF.md" in manifest.split("sha256  path")[0]  # listed as left out
    digest = (tmp_path / "one" / f"{first.name}.sha256").read_text(encoding="utf-8")
    assert digest.endswith(f"  {first.name}\n")


def test_the_table_list_matches_the_models() -> None:
    current = schema_doc.OUTPUT.read_text(encoding="utf-8")
    assert current == schema_doc.render(schema_doc.all_tables()), (
        "docs/DATA_SCHEMA_TABLES.md is out of date: run python tools/handover/schema_doc.py"
    )


def test_the_overview_describes_every_table() -> None:
    # A table is described by a row of the overview whose first cell is its name.
    overview = (ROOT / "docs" / "DATA_SCHEMA.md").read_text(encoding="utf-8")
    described = set(re.findall(r"(?m)^\| `([a-z_]+\.[a-z_]+)` \|", overview))
    tables = {t.fullname for t in schema_doc.all_tables()}
    assert sorted(tables - described) == [], "tables without a row in docs/DATA_SCHEMA.md"
    assert sorted(described - tables) == [], "rows of docs/DATA_SCHEMA.md without a table"


def test_handed_over_documents_carry_no_hour_estimate() -> None:
    """Internal estimates stay out of the package (owner, 04.12.2026): a handed-over document
    never names hours of the plan ("126,5 ч core", "≈108 ч всего")."""
    estimate = re.compile(r"\d+(?:[,.]\d+)? ч (?:core|всего)")
    found = [
        path
        for path in subprocess.run(  # noqa: S603 - fixed arguments
            ["git", "-C", str(ROOT), "ls-files", "*.md"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
        if not package.internal(path) and estimate.search((ROOT / path).read_text(encoding="utf-8"))
    ]
    assert found == []
