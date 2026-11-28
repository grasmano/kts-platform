"""Boundaries the whole code keeps (R003, R004, R049), checked on the source itself.

- R003: no language model decides anything — no AI library is imported or declared.
- R004: no personal data leaves for an outside service — the only address outside this
  computer the code knows is the NBP's public API, asked for exchange rates by date; the
  network is used only by the launcher and the backup (both the application's own loopback
  address) and by the rates.
- R049: identifiers in the code are English, so plain ASCII; texts for people live in the
  catalogues.

The code kept these before this test, which is a guard, not a first proof; it was checked by
breaking each rule on purpose.
"""

import ast
import io
import re
import tokenize
import tomllib
from pathlib import Path

import pytest

# The module's own code: the platform's other parts (Erply in WP4) have boundaries of their own.
ROOT = Path(__file__).resolve().parents[3]
MODULE = ROOT / "app" / "modules" / "logistics_audit"
CODE = sorted(path for path in MODULE.rglob("*.py") if "__pycache__" not in path.parts)
AI_LIBRARIES = frozenset(
    {
        "openai",
        "anthropic",
        "google.generativeai",
        "google.genai",
        "langchain",
        "llama_index",
        "cohere",
        "mistralai",
        "ollama",
        "transformers",
        "llama_cpp",
    }
)
NETWORK_MODULES = frozenset(
    {"urllib.request", "http.client", "socket", "requests", "httpx", "aiohttp", "urllib3"}
)
# Only the NBP rates fetch (the launcher and the backup stayed with the desktop).
NETWORK_USERS = frozenset({"app/modules/logistics_audit/services/rates.py"})
OUTSIDE_HOSTS = frozenset({"api.nbp.pl"})
LOOPBACK = frozenset({"127.0.0.1", "localhost"})


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def imports(path: Path) -> set[str]:
    return imported(path.read_text(encoding="utf-8"))


def imported(source: str) -> set[str]:
    """Every module a source imports, in whatever form."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            # "from urllib import request" brings in urllib.request.
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.request",
        "from urllib.request import urlopen",
        "from urllib import request",
        "from http import client",
        "import socket as s",
    ],
)
def test_r004_every_form_of_a_network_import_is_seen(source: str) -> None:
    assert any(within(name, NETWORK_MODULES) for name in imported(source)), source


def within(name: str, modules: frozenset[str]) -> bool:
    return any(name == module or name.startswith(module + ".") for module in modules)


def test_r003_no_ai_library_is_imported_or_declared() -> None:
    for path in CODE:
        assert not [name for name in imports(path) if within(name, AI_LIBRARIES)], relative(path)
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = [*project["dependencies"], *project["optional-dependencies"]["dev"]]
    names = {re.split(r"[=<>\[ ]", item, maxsplit=1)[0].lower() for item in declared}
    assert not names & {name.split(".")[0] for name in AI_LIBRARIES}


def test_r004_only_the_rates_use_the_network() -> None:
    users = {
        relative(path)
        for path in CODE
        if any(within(name, NETWORK_MODULES) for name in imports(path))
    }
    assert users <= NETWORK_USERS, sorted(users - NETWORK_USERS)


def test_r004_the_only_outside_address_is_the_nbp() -> None:
    hosts: set[str] = set()
    for path in CODE:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                hosts.update(re.findall(r"https?://([\w.\-]+)", node.value))
    assert hosts - LOOPBACK <= OUTSIDE_HOSTS, sorted(hosts - LOOPBACK)


def test_r049_identifiers_are_english() -> None:
    for path in [*CODE, *(ROOT / "tests" / "modules" / "logistics_audit").rglob("*.py")]:
        if "__pycache__" in path.parts:
            continue
        tokens = tokenize.generate_tokens(io.StringIO(path.read_text(encoding="utf-8")).readline)
        names = {token.string for token in tokens if token.type == tokenize.NAME}
        assert all(name.isascii() for name in names), relative(path)
    declared = re.compile(r"\b(?:var|let|const|function)\s+([^\s=(;,]+)")
    for path in (MODULE / "web" / "static" / "js").glob("*.js"):
        names = set(declared.findall(path.read_text(encoding="utf-8")))
        assert all(name.isascii() for name in names), relative(path)
