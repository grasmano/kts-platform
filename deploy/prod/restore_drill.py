"""Restore drill of one backup copy (SECURITY_BASELINE §14, §6.1; acceptance S14).

Runs on the administrator's machine with Docker, never on the server: the private age key is not
kept there (§6.1). Everything happens in throwaway containers on an internal Docker network; the
decrypted dump never touches the disk (age streams it into pg_restore).

    python deploy/prod/restore_drill.py --copy <folder of one copy> --identity <age key file> \
        --env-file <platform.env restored from the offline copy> --release <image tag>

The folder holds db.dump.age, uploads.tar.age, SHA256SUMS and manifest.json, as the backup wrote
them. The images kts-platform, kts-postgres and kts-backup of <release> must exist locally
(built from the release's Git tag). ``--serve PORT`` keeps the restored application on
127.0.0.1:PORT until Enter is pressed, for the administrator's own sign-in with TOTP (step 5 of
§14).

Steps (§14): the copy complete, its checksums against SHA256SUMS and the manifest (any problem
stops the drill before anything is decrypted); the key versions of the manifest present in the
restored keys; restore; rows per table exactly as in the copy (before migrations); the stored files
of the restored database present in the uploads archive with their hashes; migrations;
verify-mfa-secrets and verify-secrets; /readyz. The report (no secrets, no data, no database error
text) goes next to the copy. ``--check-only`` runs the first checks alone, as the emergency
restore needs (RUNBOOK, section 7); ``--verbose`` shows the error text of a failed step on screen.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

COPY_FILES = ("db.dump.age", "uploads.tar.age", "SHA256SUMS", "manifest.json")
VERIFY_LINE = re.compile(r"^(?P<what>.+) decrypted: (?P<ok>\d+); failed: (?P<failed>\d+)$")
# The same schemas as the backup's manifest (deploy/prod/backup/backup.sh).
ROW_COUNTS_SQL = """
SELECT coalesce(json_object_agg(name, rows ORDER BY name), '{}'::json) FROM (
  SELECT table_schema || '.' || table_name AS name,
         (xpath('/row/c/text()', query_to_xml(
           format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name),
           false, true, '')))[1]::text::bigint AS rows
  FROM information_schema.tables
  WHERE table_type = 'BASE TABLE'
    AND table_schema IN ('core', 'catalog', 'erply', 'supply_planner', 'logistics_audit')
) AS counted
"""
# Imports of Logistics Audit that keep their file (services/imports.py FILE_KEEPING_STATUSES),
# as backup.sh lists them.
STORED_FILES_SQL = (
    "SELECT sha256 FROM logistics_audit.import_file "
    "WHERE status IN ('imported', 'pending_review') ORDER BY 1"
)
# Where the application keeps them on the uploads volume (KTS_LA_DATA_DIR/files, Dockerfile).
STORED_FILES_DIR = "logistics_audit/files"
# Inside a throwaway container with no network: unpack the archive from stdin, hash the stored
# files of Logistics Audit. Only "<sha256>  <path>" lines come back, never content.
HASH_STORED_FILES = (
    "set -e; mkdir -p /tmp/u; tar -x -C /tmp/u; cd /tmp/u; "
    f"if [ -d {STORED_FILES_DIR} ]; then "
    f"find {STORED_FILES_DIR} -type f -name '*.xlsx' -exec sha256sum {{}} +; fi"
)
# A TCP forwarder for --serve: listens on 8080, passes each connection to the application.
FORWARDER = """
import asyncio

async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()

async def handle(reader, writer):
    upstream_reader, upstream_writer = await asyncio.open_connection("@WEB@", 8000)
    await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer))

async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 8080)
    await server.serve_forever()

asyncio.run(main())
"""
READYZ = (
    "import urllib.request; "
    "print(urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=5).status)"
)


# --- Pure parts (tested in tests/integration/test_deploy_prod_restore.py) -----------------------


def parse_env_file(text: str) -> dict[str, str]:
    """KEY=value lines; comments and blank lines skipped; no quoting, as in platform.env."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def key_ids(keys: str) -> set[str]:
    """Versions in a "<key_id>:<key>,..." list; the keys themselves are never returned."""
    return {item.split(":", 1)[0].strip() for item in keys.split(",") if ":" in item}


def missing_key_ids(manifest: Mapping[str, object], env: Mapping[str, str]) -> dict[str, list[str]]:
    """Key versions the copy needs that the restored environment does not have."""
    missing: dict[str, list[str]] = {}
    for manifest_key, env_key in (
        ("totp_key_ids", "KTS_TOTP_KEYS"),
        ("secret_key_ids", "KTS_SECRET_KEYS"),
    ):
        needed = manifest.get(manifest_key) or []
        assert isinstance(needed, list)
        absent = sorted(set(map(str, needed)) - key_ids(env.get(env_key, "")))
        if absent:
            missing[env_key] = absent
    return missing


ENCRYPTED = ("db.dump.age", "uploads.tar.age")
SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def checksum_problems(folder: Path, manifest: Mapping[str, object]) -> list[str]:
    """Both encrypted files listed in SHA256SUMS once each, nothing else, each matching its file;
    the manifest names exactly the same files with the same sums. An empty, partial, repeated or
    extra entry is a problem, not a pass (review of Gate 5)."""
    listed: dict[str, str] = {}
    problems = []
    for line in (folder / "SHA256SUMS").read_text("utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or not SHA256.match(parts[0]):
            problems.append("SHA256SUMS: a line is not '<sha256>  <file>'")
            continue
        name = parts[1].lstrip("*")
        if name in listed:
            problems.append(f"SHA256SUMS lists {name} more than once")
        listed[name] = parts[0]
    if sorted(listed) != sorted(ENCRYPTED):
        problems.append(f"SHA256SUMS lists {sorted(listed)}, expected {list(ENCRYPTED)}")
    files = manifest.get("files")
    if not isinstance(files, dict) or sorted(files) != sorted(ENCRYPTED):
        problems.append(f"the manifest's files are not exactly {list(ENCRYPTED)}")
    elif {name: files.get(name) for name in ENCRYPTED} != {
        name: listed.get(name) for name in ENCRYPTED
    }:
        problems.append("the manifest's checksums differ from SHA256SUMS")
    for name in ENCRYPTED:
        if name in listed and (folder / name).is_file() and _digest(folder / name) != listed[name]:
            problems.append(f"{name}: checksum differs")
    return problems


@dataclass(frozen=True)
class CountRow:
    table: str
    manifest: int | None
    restored: int | None

    @property
    def problem(self) -> str:
        if self.restored is None:
            return "missing after restore"
        if self.manifest is None:
            return "not in the manifest"
        if self.restored != self.manifest:
            return "rows differ"
        return ""


def compare_counts(manifest: Mapping[str, int], restored: Mapping[str, int]) -> list[CountRow]:
    """Rows per table, before migrations. The backup counts them in the snapshot of the dump
    itself, so every table must match exactly: losing rows is a failure, however few remain
    (review of Gate 5)."""
    tables = sorted(set(manifest) | set(restored))
    return [CountRow(name, manifest.get(name), restored.get(name)) for name in tables]


def stored_file_problems(expected: Sequence[str], listing: str) -> list[str]:
    """Each stored file the restored database refers to (sha256 of a Logistics Audit import that
    keeps its file) is in the uploads archive at the very path the application reads it from
    (``logistics_audit/files/<sha256>.xlsx``), with content of that hash: a file of the same name
    in another folder does not count (review of Gate 5). ``listing`` is ``sha256sum`` output over
    the extracted files, paths relative to the volume. Names only, never content."""
    present: dict[str, str] = {}
    for line in listing.splitlines():
        parts = line.split(maxsplit=1)
        if len(parts) == 2:
            present[parts[1].strip().lstrip("*").removeprefix("./")] = parts[0]
    problems = []
    for sha in expected:
        actual = present.get(f"{STORED_FILES_DIR}/{sha}.xlsx")
        if actual is None:
            problems.append(f"{sha[:12]}… missing")
        elif actual != sha:
            problems.append(f"{sha[:12]}… content differs")
    return problems


def stored_count_problem(manifest: Mapping[str, object], expected: Sequence[str]) -> str:
    """The manifest's count of stored files is the count of the restored database: the backup
    reads both from one snapshot (review of Gate 5: a wrong count passed every check)."""
    counted = manifest.get("stored_files")
    if not isinstance(counted, int) or isinstance(counted, bool):
        return "the manifest has no count of stored files"
    if counted != len(expected):
        return f"the manifest counts {counted}, the database {len(expected)}"
    return ""


def parse_verify(output: str) -> tuple[int, int] | None:
    """(decrypted, failed) from the last line of verify-mfa-secrets or verify-secrets."""
    for line in reversed(output.strip().splitlines()):
        matched = VERIFY_LINE.match(line.strip())
        if matched:
            return int(matched.group("ok")), int(matched.group("failed"))
    return None


@dataclass
class Report:
    copy: str
    started: str
    checks: list[tuple[str, str]] = field(default_factory=list)
    counts: list[CountRow] = field(default_factory=list)

    def record(self, name: str, problem: str = "") -> None:
        self.checks.append((name, problem))
        print(f"FAIL {name}: {problem}" if problem else f"OK   {name}", flush=True)

    @property
    def passed(self) -> bool:
        return all(not problem for _, problem in self.checks)

    def markdown(self) -> str:
        lines = [
            f"# Пробное восстановление копии {self.copy}",
            "",
            f"Начато: {self.started}. Итог автоматических шагов: "
            f"**{'пройдены' if self.passed else 'есть ошибки'}**.",
            "",
            "| Шаг | Итог |",
            "|---|---|",
        ]
        lines += [f"| {name} | {problem or 'OK'} |" for name, problem in self.checks]
        lines += [
            "",
            "## Строки по таблицам",
            "",
            "| Таблица | В манифесте | После восстановления | |",  # noqa: RUF001
        ]
        lines += ["|---|---:|---:|---|"]
        for row in self.counts:
            manifest = "—" if row.manifest is None else str(row.manifest)
            restored = "—" if row.restored is None else str(row.restored)
            lines.append(f"| {row.table} | {manifest} | {restored} | {row.problem} |")
        lines += [
            "",
            "## Заполняет проводящий",
            "",
            "- Секреты восстановлены из офлайн-копии (где, кто):",
            "- Вход проводящего администратора с паролем и TOTP (`--serve`): да / нет",  # noqa: RUF001
            "- Проводил, дата:",
            "",
        ]
        return "\n".join(lines)


# --- Docker steps ----------------------------------------------------------------------------


def docker_cli() -> str:
    found = shutil.which("docker")
    if found is None:
        raise RuntimeError("the docker CLI is not on PATH")
    return found


# --verbose: the error text of a failed step goes to the terminal, never into the report.
VERBOSE = False


def _failed(what: str, codes: str, stderr: bytes) -> RuntimeError:
    """The error of a step names the step and its exit codes only: PostgreSQL may quote a value of
    a row in its message (DETAIL of a constraint, COPY context), and the report goes to the journal
    (review of Gate 5). The text itself only with --verbose, on the screen."""
    if VERBOSE and stderr:
        print(
            f"--- {what}: error text (may hold customer data: never attach it) ---\n"
            f"{stderr.decode(errors='replace')[-2000:]}\n--- end ---",
            file=sys.stderr,
            flush=True,
        )
    return RuntimeError(f"{what} failed ({codes}); details: run again with --verbose")


def docker(*args: str, check: bool = True, stdin: bytes | None = None) -> str:
    result = subprocess.run(  # noqa: S603 - the docker CLI with arguments built here
        [docker_cli(), *args], input=stdin, capture_output=True, check=False
    )
    if check and result.returncode != 0:
        # The command line may carry a database password of this drill: name only its verb.
        raise _failed(f"docker {args[0]}", f"exit {result.returncode}", result.stderr)
    return result.stdout.decode(errors="replace")


def stream(source: Sequence[str], sink: Sequence[str], what: str) -> str:
    """``docker <source> | docker <sink>``: the decrypted bytes stay in the pipe. Returns what
    the sink printed."""
    producer = subprocess.Popen([docker_cli(), *source], stdout=subprocess.PIPE)  # noqa: S603
    consumer = subprocess.run(  # noqa: S603
        [docker_cli(), *sink], stdin=producer.stdout, capture_output=True, check=False
    )
    assert producer.stdout is not None
    producer.stdout.close()
    produced = producer.wait()
    if produced != 0 or consumer.returncode != 0:
        raise _failed(what, f"exit {produced} and {consumer.returncode}", consumer.stderr)
    return consumer.stdout.decode(errors="replace")


def mount(path: Path, target: str) -> str:
    return f"--mount=type=bind,source={path.resolve()},target={target},readonly"


def check_copy(folder: Path, report: Report) -> dict[str, object] | None:
    """The copy is complete and intact. None: stop before anything is decrypted or restored."""
    absent = [name for name in COPY_FILES if not (folder / name).is_file()]
    if absent:
        report.record("copy complete", "missing " + ", ".join(absent))
        return None
    report.record("copy complete")
    try:
        manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    except ValueError:
        report.record("manifest readable", "not JSON")
        return None
    if not isinstance(manifest, dict):
        report.record("manifest readable", "not an object")
        return None
    problems = checksum_problems(folder, manifest)
    report.record("checksums", "; ".join(problems))
    if problems:
        return None  # a damaged or partial copy is never restored (review of Gate 5)
    if not isinstance(manifest.get("row_counts"), dict):
        report.record("row counts in the manifest", "missing: nothing to compare the restore with")
        return None
    return manifest


def run_drill(args: argparse.Namespace) -> Report:
    folder = Path(args.copy)
    report = Report(folder.name, dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"))
    manifest = check_copy(folder, report)
    if manifest is None or args.check_only:
        return report

    env = parse_env_file(Path(args.env_file).read_text("utf-8"))
    missing = missing_key_ids(manifest, env)
    report.record(
        "key versions of the manifest present",
        "; ".join(f"{name} lacks {', '.join(ids)}" for name, ids in missing.items()),
    )

    tag = secrets.token_hex(4)
    net, pg, web = f"kts-drill-{tag}", f"kts-drill-pg-{tag}", f"kts-drill-web-{tag}"
    serve_net, forward = f"{net}-serve", f"kts-drill-fwd-{tag}"
    passwords = {name: secrets.token_hex(32) for name in ("SUPER", "OWNER", "WEB", "BACKUP")}
    app_image, backup_image = f"kts-platform:{args.release}", f"kts-backup:{args.release}"
    postgres_image = f"kts-postgres:{args.release}"
    initdb = Path(__file__).resolve().parent / "initdb"
    work = Path(tempfile.mkdtemp(prefix="kts-drill-"))
    app_env = work / "app.env"
    app_env.write_text(
        "KTS_ENVIRONMENT=prod\n"
        f"KTS_TOTP_KEYS={env.get('KTS_TOTP_KEYS', '')}\n"
        f"KTS_SECRET_KEYS={env.get('KTS_SECRET_KEYS', '')}\n"
        f"KTS_DATABASE_URL=postgresql+psycopg://kts_web:{passwords['WEB']}@{pg}:5432/kts\n"
        f"KTS_PUBLIC_ORIGIN=http://127.0.0.1:{args.serve or 8000}\n",
        "utf-8",
    )
    app_env.chmod(0o600)
    try:
        # The restored data never gets a route out: an internal network (SECURITY_BASELINE §14).
        docker("network", "create", "--internal", net)
        docker(
            "run", "-d", "--rm", "--name", pg, "--network", net, "--user", "999:999",
            "-e", f"POSTGRES_PASSWORD={passwords['SUPER']}",
            "-e", "POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=peer",
            "-e", f"KTS_OWNER_DB_PASSWORD={passwords['OWNER']}",
            "-e", f"KTS_WEB_DB_PASSWORD={passwords['WEB']}",
            "-e", f"KTS_BACKUP_DB_PASSWORD={passwords['BACKUP']}",
            mount(initdb, "/docker-entrypoint-initdb.d"), postgres_image,
        )  # fmt: skip
        wait_for_database(pg)

        # The copy and the key belong to the administrator (mode 0600): read them as that user.
        as_owner: list[str] = []
        if sys.platform != "win32":
            as_owner = ["--user", f"{os.getuid()}:{os.getgid()}"]
        decrypt = [
            "run", "--rm", "-i", "--network", "none", *as_owner, "--entrypoint", "age",
            mount(folder, "/copy"), mount(Path(args.identity), "/key/identity"), backup_image,
            "--decrypt", "--identity", "/key/identity",
        ]  # fmt: skip
        try:
            stream(
                [*decrypt, "/copy/db.dump.age"],
                ["exec", "-i", pg, "pg_restore", "-U", "postgres", "-d", "kts", "--exit-on-error"],
                "database restore",
            )
            report.record("database restored")
        except RuntimeError as error:
            report.record("database restored", str(error))
            return report

        # Rows before the migrations: a migration of a newer release may add rows of its own.
        restored = json.loads(
            docker("exec", pg, "psql", "-U", "postgres", "-d", "kts", "-Atc", ROW_COUNTS_SQL)
        )
        row_counts = manifest["row_counts"]
        assert isinstance(row_counts, dict)
        report.counts = compare_counts(row_counts, restored)
        bad = [f"{row.table} {row.problem}" for row in report.counts if row.problem]
        report.record("rows per table, exactly as in the copy", "; ".join(bad))

        # The stored files: extracted in a throwaway container, hashed, compared with the
        # imports of the restored database that keep their file (review of Gate 5).
        expected = docker(
            "exec", pg, "psql", "-U", "postgres", "-d", "kts", "-Atc", STORED_FILES_SQL,
        ).split()  # fmt: skip
        counted = stored_count_problem(manifest, expected)
        report.record("stored files counted in the manifest", counted)
        try:
            listing = stream(
                [*decrypt, "/copy/uploads.tar.age"],
                [
                    "run", "--rm", "-i", "--network", "none", "--entrypoint", "sh", backup_image,
                    "-c", HASH_STORED_FILES,
                ],
                "uploads archive",
            )  # fmt: skip
            report.record(
                f"stored files present and intact ({len(expected)})",
                "; ".join(stored_file_problems(expected, listing)),
            )
        except RuntimeError as error:
            report.record("uploads archive readable", str(error))

        owner_url = f"postgresql+psycopg://kts_owner:{passwords['OWNER']}@{pg}:5432/kts"
        try:
            docker(
                "run", "--rm", "--network", net, "-e", f"KTS_DATABASE_URL={owner_url}",
                app_image, "python", "-m", "app.cli", "migrate",
            )  # fmt: skip
            report.record("migrations")
        except RuntimeError as error:
            report.record("migrations", str(error))

        for command, label in (
            ("verify-mfa-secrets", "TOTP secrets decrypt"),
            ("verify-secrets", "integration credentials decrypt"),
        ):
            output = docker(
                "run", "--rm", "--network", net, "--env-file", str(app_env), app_image,
                "python", "-m", "app.cli", command, check=False,
            )  # fmt: skip
            parsed = parse_verify(output)
            if parsed is None:
                report.record(label, "no result line")
            else:
                ok, failed = parsed
                report.record(f"{label} ({ok} ok)", f"{failed} failed" if failed else "")

        # The application stays on the internal network. For the sign-in (--serve) only a
        # forwarder joins both networks: it holds no data, and 127.0.0.1:PORT reaches the
        # application through it, while the application itself has no route out (review of
        # Gate 5).
        docker("run", "-d", "--rm", "--name", web, "--network", net, "--env-file", str(app_env),
               app_image)  # fmt: skip
        status = wait_for_ready(web)
        report.record("/readyz", "" if status == "200" else f"answer {status or 'none'}")
        if args.serve:
            docker("network", "create", serve_net)
            docker(
                "run", "-d", "--rm", "--name", forward, "--network", serve_net,
                "-p", f"127.0.0.1:{args.serve}:8080", "--entrypoint", "python", app_image,
                "-c", FORWARDER.replace("@WEB@", web),
            )  # fmt: skip
            docker("network", "connect", net, forward)
            print(f"Restored instance: http://127.0.0.1:{args.serve}/ - sign in, then press Enter.")
            input()
        return report
    finally:
        for container in (forward, web, pg):
            docker("rm", "-f", container, check=False)
        for network_name in (serve_net, net):
            docker("network", "rm", network_name, check=False)
        shutil.rmtree(work, ignore_errors=True)


def wait_for_database(container: str) -> None:
    for _ in range(120):
        ready = docker("exec", container, "pg_isready", "-h", "127.0.0.1", "-d", "kts", check=False)
        if "accepting connections" in ready:
            return
        time.sleep(1)
    raise RuntimeError("the drill database did not start")


def wait_for_ready(container: str) -> str:
    for _ in range(60):
        status = docker("exec", container, "python", "-c", READYZ, check=False).strip()
        if status == "200":
            return status
        time.sleep(1)
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--copy", required=True, help="folder of one backup copy")
    parser.add_argument("--identity", help="age private key file (offline copy)")
    parser.add_argument("--env-file", help="platform.env from the offline copy")
    parser.add_argument("--release", help="image tag: kts-platform:<release>")
    parser.add_argument("--serve", type=int, help="keep the instance on 127.0.0.1:PORT")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="only check that the copy is complete and intact (before an emergency restore)",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="show the error text of a failed step on screen"
    )
    args = parser.parse_args(argv)
    if not args.check_only and not (args.identity and args.env_file and args.release):
        parser.error("--identity, --env-file and --release are needed unless --check-only")
    global VERBOSE
    VERBOSE = args.verbose

    report = run_drill(args)
    if args.check_only:
        return 0 if report.passed else 1
    target = Path(args.copy) / f"restore-report-{dt.date.today():%Y-%m-%d}.md"
    target.write_text(report.markdown(), "utf-8")
    print(f"Report: {target}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
