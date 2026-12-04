"""Restore drill of one backup copy (SECURITY_BASELINE §14, §6.1; acceptance S14).

Runs on the administrator's machine with Docker, never on the server: the private age key is not
kept there (§6.1). Everything happens in throwaway containers on an internal Docker network; the
decrypted dump never touches the disk (age streams it into pg_restore).

    python deploy/prod/restore_drill.py --copy <folder of one copy> --identity <age key file> \
        --env-file <platform.env restored from the offline copy> --release <image tag>

The folder holds db.dump.age, uploads.tar.age, SHA256SUMS and manifest.json, as the backup wrote
them. The images kts-platform:<release> and kts-backup:<release> must exist locally (built from
the release's Git tag). ``--serve PORT`` keeps the restored application on 127.0.0.1:PORT until
Enter is pressed, for the administrator's own sign-in with TOTP (step 5 of §14).

Steps (§14): checksums; the key versions of the manifest present in the restored keys; restore;
migrations; /readyz; rows per table against the manifest; verify-mfa-secrets and verify-secrets;
the uploads archive readable. The report (no secrets, no data) goes next to the copy.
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
POSTGRES_IMAGE = (
    "postgres:16.16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8"
)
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


def checksum_problems(folder: Path) -> list[str]:
    problems = []
    for line in (folder / "SHA256SUMS").read_text("utf-8").splitlines():
        if not line.strip():
            continue
        expected, name = line.split(maxsplit=1)
        name = name.lstrip("*")
        digest = hashlib.sha256()
        with (folder / name).open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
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
            return ""
        if self.manifest > 0 and self.restored == 0:
            return "empty after restore"
        return ""


def compare_counts(manifest: Mapping[str, int], restored: Mapping[str, int]) -> list[CountRow]:
    """Rows per table. The manifest counts come just after the dump, not from its snapshot, so a
    busy table may differ a little; a table missing or emptied by the restore is a failure."""
    tables = sorted(set(manifest) | set(restored))
    return [CountRow(name, manifest.get(name), restored.get(name)) for name in tables]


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


def docker(*args: str, check: bool = True, stdin: bytes | None = None) -> str:
    result = subprocess.run(  # noqa: S603 - the docker CLI with arguments built here
        [docker_cli(), *args], input=stdin, capture_output=True, check=False
    )
    if check and result.returncode != 0:
        # The command line may carry a database password of this drill: show only its verb.
        raise RuntimeError(
            f"docker {args[0]} failed: {result.stderr.decode(errors='replace')[-400:]}"
        )
    return result.stdout.decode(errors="replace")


def stream(source: Sequence[str], sink: Sequence[str]) -> None:
    """``docker <source> | docker <sink>``: the decrypted bytes stay in the pipe."""
    producer = subprocess.Popen([docker_cli(), *source], stdout=subprocess.PIPE)  # noqa: S603
    consumer = subprocess.run(  # noqa: S603
        [docker_cli(), *sink], stdin=producer.stdout, capture_output=True, check=False
    )
    assert producer.stdout is not None
    producer.stdout.close()
    if producer.wait() != 0 or consumer.returncode != 0:
        raise RuntimeError(f"stream failed: {consumer.stderr.decode(errors='replace')[-400:]}")


def mount(path: Path, target: str) -> str:
    return f"--mount=type=bind,source={path.resolve()},target={target},readonly"


def run_drill(args: argparse.Namespace) -> Report:
    folder = Path(args.copy)
    report = Report(folder.name, dt.datetime.now(dt.UTC).strftime("%Y-%m-%d %H:%M UTC"))
    absent = [name for name in COPY_FILES if not (folder / name).is_file()]
    if absent:
        report.record("copy complete", "missing " + ", ".join(absent))
        return report
    report.record("copy complete")
    report.record("checksums", "; ".join(checksum_problems(folder)))

    manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
    env = parse_env_file(Path(args.env_file).read_text("utf-8"))
    missing = missing_key_ids(manifest, env)
    report.record(
        "key versions of the manifest present",
        "; ".join(f"{name} lacks {', '.join(ids)}" for name, ids in missing.items()),
    )

    tag = secrets.token_hex(4)
    net, pg, web = f"kts-drill-{tag}", f"kts-drill-pg-{tag}", f"kts-drill-web-{tag}"
    passwords = {name: secrets.token_hex(32) for name in ("SUPER", "OWNER", "WEB", "BACKUP")}
    app_image, backup_image = f"kts-platform:{args.release}", f"kts-backup:{args.release}"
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
        docker("network", "create", "--internal", net)
        docker(
            "run", "-d", "--rm", "--name", pg, "--network", net, "--user", "999:999",
            "-e", f"POSTGRES_PASSWORD={passwords['SUPER']}",
            "-e", "POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=peer",
            "-e", f"KTS_OWNER_DB_PASSWORD={passwords['OWNER']}",
            "-e", f"KTS_WEB_DB_PASSWORD={passwords['WEB']}",
            "-e", f"KTS_BACKUP_DB_PASSWORD={passwords['BACKUP']}",
            mount(initdb, "/docker-entrypoint-initdb.d"), POSTGRES_IMAGE,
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
            )
            report.record("database restored")
        except RuntimeError as error:
            report.record("database restored", str(error))
            return report

        try:
            stream(
                [*decrypt, "/copy/uploads.tar.age"],
                [
                    "run",
                    "--rm",
                    "-i",
                    "--network",
                    "none",
                    "--entrypoint",
                    "tar",
                    backup_image,
                    "-t",
                ],
            )
            report.record("uploads archive readable")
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

        restored = json.loads(
            docker("exec", pg, "psql", "-U", "postgres", "-d", "kts", "-Atc", ROW_COUNTS_SQL)
        )
        report.counts = compare_counts(manifest.get("row_counts") or {}, restored)
        bad = [f"{row.table} {row.problem}" for row in report.counts if row.problem]
        report.record("rows per table", "; ".join(bad))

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

        publish = ["-p", f"127.0.0.1:{args.serve}:8000"] if args.serve else []
        network = ["--network", f"{net}-serve"] if args.serve else ["--network", net]
        if args.serve:
            docker("network", "create", f"{net}-serve")
        docker(
            "run",
            "-d",
            "--rm",
            "--name",
            web,
            *network,
            *publish,
            "--env-file",
            str(app_env),
            app_image,
        )
        if args.serve:
            docker("network", "connect", net, web)
        status = wait_for_ready(web)
        report.record("/readyz", "" if status == "200" else f"answer {status or 'none'}")
        if args.serve:
            print(f"Restored instance: http://127.0.0.1:{args.serve}/ - sign in, then press Enter.")
            input()
        return report
    finally:
        for container in (web, pg):
            docker("rm", "-f", container, check=False)
        for network_name in (f"{net}-serve", net):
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
    parser.add_argument("--identity", required=True, help="age private key file (offline copy)")
    parser.add_argument("--env-file", required=True, help="platform.env from the offline copy")
    parser.add_argument("--release", required=True, help="image tag: kts-platform:<release>")
    parser.add_argument("--serve", type=int, help="keep the instance on 127.0.0.1:PORT")
    args = parser.parse_args(argv)

    report = run_drill(args)
    target = Path(args.copy) / f"restore-report-{dt.date.today():%Y-%m-%d}.md"
    target.write_text(report.markdown(), "utf-8")
    print(f"Report: {target}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
