"""The production stack as written (compose.prod.yml, Caddyfile): hardening, networks, limits.

SECURITY_BASELINE §9 (database not published, roles), §12 (containers), §13 (headers, body
limits), §3 (sign-in quota per address), ARCHITECTURE §11 (memory under 4 GB). The resolved
configuration comes from ``docker compose config`` itself, with throwaway values: what Compose
would run, not a reading of the YAML text. The running stack is checked in CI (job prod-stack,
deploy/prod/smoke_check.py).
"""

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute

from app.core.auth.service import IP_ATTEMPTS_PER_MINUTE
from app.core.middleware import SECURITY_HEADERS
from app.core.web.auth_routes import router as auth_router
from app.modules.logistics_audit.web.api import UPLOAD_PATH

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "compose.prod.yml"
CADDYFILE = ROOT / "deploy" / "prod" / "caddy" / "Caddyfile"
sys.path.insert(0, str(ROOT / "deploy" / "prod"))
import smoke_check  # noqa: E402 - deploy/prod

THROWAWAY_ENV = {
    "KTS_RELEASE": "test",
    "KTS_DOMAIN": "kts.localhost",
    "KTS_CADDY_TLS": "internal",
    "KTS_PG_SUPERUSER_PASSWORD": "a" * 64,
    "KTS_OWNER_DB_PASSWORD": "b" * 64,
    "KTS_WEB_DB_PASSWORD": "c" * 64,
    "KTS_BACKUP_DB_PASSWORD": "d" * 64,
    "KTS_TOTP_KEYS": "t1:totp",
    "KTS_SECRET_KEYS": "s1:secret",
    "KTS_BACKUP_AGE_RECIPIENT": "age1" + "q" * 58,
    "KTS_OFFSITE_SECRET_ACCESS_KEY": "e" * 40,
}
# Memory left to the operating system and the page cache on the 4 GB server (ARCHITECTURE §11).
MAX_CONTAINER_MEMORY = int(3.25 * 1024**3)


@pytest.fixture(scope="module")
def config(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    docker = shutil.which("docker")
    assert docker, "docker is needed to resolve compose.prod.yml"
    env_file = tmp_path_factory.mktemp("prod") / "platform.env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in THROWAWAY_ENV.items()), "utf-8")
    command = [docker, "compose", "-f", str(COMPOSE), "--env-file", str(env_file)]
    command += ["--profile", "backup", "config"]
    result = subprocess.run(  # noqa: S603 - fixed arguments, no user input
        [*command, "--format", "json"],
        capture_output=True,
        check=True,
        cwd=ROOT,
    )
    resolved: dict[str, Any] = json.loads(result.stdout)
    return resolved


def services(config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = config["services"]
    return found


def test_every_service_is_hardened(config: dict[str, Any]) -> None:
    for name, service in services(config).items():
        assert service.get("read_only") is True, name
        assert service.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in service.get("security_opt", []), name
        assert not service.get("privileged"), name
        assert "cap_add" not in service, name
        for volume in service.get("volumes", []):
            assert "docker.sock" not in str(volume.get("source", "")), name
        assert int(service["mem_limit"]) > 0, name
        assert float(service["cpus"]) > 0, name
        assert service["logging"]["options"] == {"max-size": "5m", "max-file": "5"}, name


def test_memory_limits_fit_the_server(config: dict[str, Any]) -> None:
    total = sum(int(service["mem_limit"]) for service in services(config).values())
    assert total <= MAX_CONTAINER_MEMORY


def test_only_caddy_is_published_and_on_unprivileged_ports(config: dict[str, Any]) -> None:
    published = {name: s["ports"] for name, s in services(config).items() if s.get("ports")}
    assert set(published) == {"caddy"}
    targets = sorted(port["target"] for port in published["caddy"])
    assert targets == [8080, 8443]
    # IPv4 only: an IPv6 port goes through Docker's proxy, which hides the client address.
    assert {port.get("host_ip") for port in published["caddy"]} == {"0.0.0.0"}  # noqa: S104


def test_database_is_on_the_internal_network_only(config: dict[str, Any]) -> None:
    assert config["networks"]["backend"]["internal"] is True
    assert set(services(config)["postgres"]["networks"]) == {"backend"}
    assert set(services(config)["migrate"]["networks"]) == {"backend"}
    assert services(config)["postgres"]["user"] == "999:999"


def test_web_trusts_forwarded_headers_only_from_caddy(config: dict[str, Any]) -> None:
    caddy_address = services(config)["caddy"]["networks"]["edge"]["ipv4_address"]
    web = services(config)["web"]
    assert web["environment"]["FORWARDED_ALLOW_IPS"] == caddy_address
    assert "--proxy-headers" in web["command"]
    workers = web["command"][web["command"].index("--workers") + 1]
    assert workers == "2"


def database_login(url: str) -> str:
    match = re.fullmatch(r"postgresql\+psycopg://([a-z_]+):[0-9a-f]{64}@postgres:5432/kts", url)
    assert match, "connection URL of an unexpected form"
    return match.group(1)


def test_each_service_uses_its_own_database_login(config: dict[str, Any]) -> None:
    svc = services(config)
    assert database_login(svc["migrate"]["environment"]["KTS_DATABASE_URL"]) == "kts_owner"
    assert database_login(svc["web"]["environment"]["KTS_DATABASE_URL"]) == "kts_web"
    assert database_login(svc["worker"]["environment"]["KTS_DATABASE_URL"]) == "kts_web"
    for name in ("web", "worker", "migrate"):
        assert svc[name]["environment"]["KTS_ENVIRONMENT"] == "prod"


def test_secrets_reach_only_the_services_that_need_them(config: dict[str, Any]) -> None:
    holders: dict[str, set[str]] = {}
    for name, service in services(config).items():
        for key, value in (service.get("environment") or {}).items():
            for secret, secret_value in THROWAWAY_ENV.items():
                if secret.endswith(("PASSWORD", "KEYS", "ACCESS_KEY")) and secret_value in str(
                    value
                ):
                    holders.setdefault(secret, set()).add(f"{name}:{key}")
    assert {s.split(":")[0] for s in holders["KTS_TOTP_KEYS"]} == {"web", "worker"}
    assert {s.split(":")[0] for s in holders["KTS_SECRET_KEYS"]} == {"web", "worker"}
    assert {s.split(":")[0] for s in holders["KTS_BACKUP_DB_PASSWORD"]} == {"postgres", "backup"}
    assert {s.split(":")[0] for s in holders["KTS_OFFSITE_SECRET_ACCESS_KEY"]} == {"backup"}
    assert {s.split(":")[0] for s in holders["KTS_PG_SUPERUSER_PASSWORD"]} == {"postgres"}
    assert {s.split(":")[0] for s in holders["KTS_OWNER_DB_PASSWORD"]} == {"postgres", "migrate"}
    assert "caddy" not in {s.split(":")[0] for names in holders.values() for s in names}


def caddyfile() -> str:
    return CADDYFILE.read_text("utf-8")


def test_caddy_body_limits_match_the_application() -> None:
    text = caddyfile()
    assert f"@upload path {UPLOAD_PATH}\n" in text
    assert f"@other not path {UPLOAD_PATH}\n" in text
    assert re.search(r"request_body @upload \{\s*max_size 25MB\s*\}", text)
    assert re.search(r"request_body @other \{\s*max_size 1MB\s*\}", text)


def test_caddy_sign_in_quota_covers_every_sign_in_form() -> None:
    text = caddyfile()
    assert re.search(rf"key \{{remote_host\}}\s*events {IP_ATTEMPTS_PER_MINUTE}\s*window 1m", text)
    matched = re.search(r"@signin \{\s*method POST\s*path ([^\n]+)\n", text)
    assert matched
    caddy_paths = set(matched.group(1).split())
    posted = {
        route.path
        for route in auth_router.routes
        if isinstance(route, APIRoute) and "POST" in (route.methods or set())
    }
    # Every unauthenticated form that checks a password, a code or a token.
    for path in ("/login", "/login/mfa", "/access/{token}"):
        assert path in posted
    assert caddy_paths == {"/login", "/login/mfa", "/access/*"}


def test_caddy_has_no_admin_endpoint_and_redirects_to_the_domain() -> None:
    text = caddyfile()
    assert "\tadmin off\n" in text
    assert "redir https://{$KTS_DOMAIN}{uri} 308" in text


def test_smoke_check_expects_the_application_headers() -> None:
    app_headers = {name.decode(): value.decode() for name, value in SECURITY_HEADERS}
    for name, expected in smoke_check.EXPECTED_HEADERS.items():
        assert app_headers[name] == expected
    assert smoke_check.UPLOAD_PATH == UPLOAD_PATH


def test_smoke_check_header_problems() -> None:
    good = dict(smoke_check.EXPECTED_HEADERS)
    assert smoke_check.header_problems(good) == []
    missing = {k: v for k, v in good.items() if k != "referrer-policy"}
    assert smoke_check.header_problems(missing) == ["referrer-policy missing"]
    changed = good | {"content-security-policy": "default-src *", "server": "Caddy"}
    assert smoke_check.header_problems(changed) == [
        "content-security-policy differs",
        "server header present",
    ]


def test_smoke_check_redirect_and_edge_refusal() -> None:
    redirect = smoke_check.Reply(308, {"location": "https://kts.localhost/healthz"})
    assert smoke_check.redirect_problems(redirect, "kts.localhost") == []
    elsewhere = smoke_check.Reply(308, {"location": "https://evil.example/healthz"})
    assert smoke_check.redirect_problems(elsewhere, "kts.localhost") == [
        "location is not the HTTPS address of the same path"
    ]
    assert smoke_check.redirect_problems(smoke_check.Reply(200, {}), "kts.localhost") == [
        "status 200, expected 308",
        "location is not the HTTPS address of the same path",
    ]
    assert smoke_check.refused_by_edge(smoke_check.Reply(429, {}))
    app_refusal = smoke_check.Reply(429, dict(smoke_check.EXPECTED_HEADERS))
    assert not smoke_check.refused_by_edge(app_refusal)


def test_backup_runs_only_on_demand_with_the_read_only_login(config: dict[str, Any]) -> None:
    backup = services(config)["backup"]
    assert backup["profiles"] == ["backup"]
    assert backup["restart"] == "no"
    assert backup["environment"]["PGUSER"] == "kts_backup"
    # The uploads are read, never written; the copies have their own volume.
    mounts = {volume["target"]: volume for volume in backup["volumes"]}
    assert mounts["/srv/kts/data"]["read_only"] is True
    assert mounts["/backups"]["source"] == "backups"
    assert set(backup["networks"]) == {"backend", "egress"}
    # An SFTP storage (Storage Box) gets its host key pinned (security review of Gate 5).
    assert "KTS_OFFSITE_KNOWN_HOSTS" in backup["environment"]
    # Never an encryption key of the application, never the private age key.
    for key in backup["environment"]:
        assert key not in {"KTS_TOTP_KEYS", "KTS_SECRET_KEYS", "KTS_DATABASE_URL"}
        assert "IDENTITY" not in key


SERVER = ROOT / "deploy" / "prod" / "server"


def test_backup_timer_runs_nightly_at_two_in_tallinn() -> None:
    timer = (SERVER / "systemd" / "kts-backup.timer").read_text("utf-8")
    assert "OnCalendar=*-*-* 02:00:00 Europe/Tallinn\n" in timer
    assert "Persistent=true\n" in timer
    service = (SERVER / "systemd" / "kts-backup.service").read_text("utf-8")
    assert "OnFailure=kts-backup-failed.service\n" in service
    assert "kts-compose.sh --profile backup run --rm backup\n" in service


def test_systemd_units_point_to_files_of_the_repository() -> None:
    for unit in (SERVER / "systemd").iterdir():
        for target in re.findall(r"@REPO@/(\S+)", unit.read_text("utf-8")):
            assert (ROOT / target).is_file(), f"{unit.name}: {target}"


def test_database_image_is_patched_and_has_no_gosu(config: dict[str, Any]) -> None:
    postgres = services(config)["postgres"]
    assert postgres["image"] == "kts-postgres:test"
    assert postgres["build"]["context"].replace("\\", "/").endswith("deploy/prod/postgres")
    dockerfile = (ROOT / "deploy" / "prod" / "postgres" / "Dockerfile").read_text("utf-8")
    assert "apt-get upgrade" in dockerfile
    assert "rm -f /usr/local/bin/gosu" in dockerfile


# --- review of Gate 5 ---------------------------------------------------------------------------

BACKSLASH = chr(92)  # psql meta-commands start with it


def test_role_passwords_never_reach_a_command_line() -> None:
    """psql reads them from its environment (getenv): the process list shows no password."""
    script = (ROOT / "deploy" / "prod" / "initdb" / "01-roles.sh").read_text("utf-8")
    assert "--set=" not in script and "-v owner_password" not in script
    for name in ("owner_password", "web_password", "backup_password"):
        assert f"{BACKSLASH}getenv {name} KTS_" in script


def test_the_monitoring_url_goes_to_curl_on_stdin() -> None:
    report = (SERVER / "report.sh").read_text("utf-8")
    assert "--config -" in report
    assert not re.search(r'curl[^\n]*"\$url"', report)


def test_the_server_scans_with_the_same_trivy_as_ci() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8")
    scan = (SERVER / "scan.sh").read_text("utf-8")
    pinned = re.search(r"aquasec/trivy:[0-9.]+@sha256:[0-9a-f]{64}", scan)
    assert pinned and pinned.group(0) in ci


# setup.sh runs the check of the resolved tree, the one checked for owners and links.
CHECK_IN_SETUP = 'sh "$real/deploy/prod/server/release_check.sh" "$real"'


def test_setup_checks_the_release_before_it_closes_ssh() -> None:
    """The whole release and root ownership are checked before root loses its SSH login."""
    setup = (SERVER / "setup.sh").read_text("utf-8")
    # Owner of the tree, then of every folder above it, then the release's own check: root runs a
    # file of the release only once nobody else can have written to it (review of Gate 5); all
    # of it before SSH changes.
    # Links inside the release are refused before it too: the owner checked is the link's, and
    # root would run what it points to (review of Gate 5).
    tree = setup.index("must belong to root and be writable by root only; first offenders")
    links = setup.index("must hold files and folders only")
    parents = setup.index('echo "setup: $dir must belong to root')
    check = setup.index(CHECK_IN_SETUP)
    sshd = setup.index('echo "== sshd"')
    assert tree < links < parents < check < sshd
    assert 'find "$real" ! -type f ! -type d -print' in setup
    # A narrow SSH rule replaces the broad one of an earlier run.
    assert "ufw delete allow 22/tcp" in setup
    # The backup timer is started by the runbook after the first backup, and verify.sh checks it.
    verify = (SERVER / "verify.sh").read_text("utf-8")
    assert "NextElapseUSecRealtime" in verify and "code_owned_by_root" in verify


def test_the_backup_needs_the_external_storage_unless_told_local(config: dict[str, Any]) -> None:
    backup = services(config)["backup"]
    assert "KTS_BACKUP_LOCAL_ONLY" in backup["environment"]
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8")
    assert 'echo "KTS_BACKUP_LOCAL_ONLY=1"' in ci
    assert "sh tools/ci/backup_drill.sh" in ci


def test_timers_run_scripts_through_sh_and_the_backup_timer_waits_for_the_runbook() -> None:
    """Review of Gate 5: no unit depends on an execute bit, and a reboot before the first backup
    by hand starts no backup timer (setup.sh enables only the disk timer)."""
    for unit in (SERVER / "systemd").glob("*.service"):
        for line in unit.read_text("utf-8").splitlines():
            if line.startswith("Exec"):
                assert line.split("=", 1)[1].startswith("/bin/sh @REPO@/"), f"{unit.name}: {line}"
    setup = (SERVER / "setup.sh").read_text("utf-8")
    enables = re.findall(r"^systemctl (?:enable|start)[^\n]*kts-[^\n]*", setup, re.MULTILINE)
    assert enables == ["systemctl enable --now kts-disk.timer"]
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text("utf-8")
    assert "sudo systemctl enable --now kts-backup.timer" in runbook


def test_no_script_runs_another_without_sh() -> None:
    """Review of Gate 5: disk-check.sh ran report.sh directly, so the disk mark depended on an
    execute bit after all. Every script of the server calls the others through sh."""
    direct = []
    for script in (ROOT / "deploy" / "prod").rglob("*.sh"):
        for number, line in enumerate(script.read_text("utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r'(^|[;&|]\s*|\bthen\s+|\belse\s+)"\$[a-z_]+/[^"]*\.sh"', code.strip()):
                direct.append(f"{script.name}:{number}")
    assert direct == []
    disk = (SERVER / "disk-check.sh").read_text("utf-8")
    assert disk.count('sh "$here/report.sh" DISK') == 2


def test_setup_checks_the_whole_release_before_ssh() -> None:
    setup = (SERVER / "setup.sh").read_text("utf-8")
    preflight = setup[: setup.index('echo "== sshd"')]
    assert CHECK_IN_SETUP in preflight
    release = (SERVER / "release.sh").read_text("utf-8")
    # Unpacked, then files and folders only, then owned by root, then the release's own check.
    unpacked = release.index('tar -xzf "$archive"')
    links = release.index("holds more than files and folders")
    owned = release.index('chmod -R go-w "$work"')
    check = release.index('sh "$work/deploy/prod/server/release_check.sh" "$work"')
    assert unpacked < links < owned < check
    assert 'find "$work" ! -type f ! -type d -print' in release


def test_the_release_check_covers_every_build_input() -> None:
    """Every source a Dockerfile copies from its build context is in release_check.sh: a release
    without it would pass the check and stop only at the first build, after SSH has changed."""
    check = (SERVER / "release_check.sh").read_text("utf-8")
    lists = dict(re.findall(r'^(\w+)="([^"]*)"', check, re.MULTILINE))
    files = set(lists["scripts"].split() + lists["build"].split() + lists["other"].split())
    folders = set(lists["folders"].split())
    contexts = {
        ROOT / "Dockerfile": "",
        ROOT / "deploy/prod/backup/Dockerfile": "deploy/prod/backup/",
        ROOT / "deploy/prod/caddy/Dockerfile": "deploy/prod/caddy/",
        ROOT / "deploy/prod/postgres/Dockerfile": "deploy/prod/postgres/",
    }
    assert set(contexts) == {ROOT / "Dockerfile", *(ROOT / "deploy/prod").glob("*/Dockerfile")}
    for dockerfile, context in contexts.items():
        assert dockerfile.relative_to(ROOT).as_posix() in files
        for line in dockerfile.read_text("utf-8").splitlines():
            parts = line.split()
            if not parts or parts[0] != "COPY" or any(p.startswith("--from") for p in parts):
                continue
            for source in [p for p in parts[1:-1] if not p.startswith("--")]:
                path = context + source.rstrip("/")
                assert path in files or path in folders, f"{dockerfile.name}: {source}"
    # The module each service starts (python -m app.x, uvicorn app.x:factory) is listed too.
    compose = (ROOT / "compose.prod.yml").read_text("utf-8")
    started = set(re.findall(r'"-m", "(app\.\w+)"', compose))
    started |= set(re.findall(r"- (app\.\w+):\w+", compose))
    assert started == {"app.cli", "app.worker", "app.main"}
    for module in started:
        assert module.replace(".", "/") + ".py" in files, module


def test_verify_checks_the_running_containers_and_scan_never_hides_a_failure() -> None:
    verify = (SERVER / "verify.sh").read_text("utf-8")
    assert "docker ps -q --filter label=com.docker.compose.project=kts" in verify
    assert "docker inspect --format '{{.Image}}'" in verify
    scan = (SERVER / "scan.sh").read_text("utf-8")
    assert "|| true" not in scan
    assert "the scanner failed on" in scan


def test_the_runbook_builds_every_scanned_image_from_the_current_release() -> None:
    """Review of Gate 5: scan.sh needs kts-backup too, which only the backup profile builds; kc
    goes through the link, so a terminal opened before a switch builds the new release."""
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text("utf-8")
    assert "`kc` — сокращение для `sudo sh /opt/kts/platform/deploy/prod/kts-compose.sh`" in runbook
    builds = re.findall(r"^\s*kc [^\n]*build[^\n]*", runbook, re.MULTILINE)
    assert builds and all("--profile backup build" in line for line in builds)
    assert "sudo sh deploy/prod/" not in runbook
    for tag in ("<новый тег>", "<прежний тег>"):
        switch = runbook.index(f"release.sh switch {tag}")
        assert runbook[switch : switch + 80].count("cd /opt/kts/platform") == 1


def test_the_uploads_volume_is_first_filled_by_one_container(config: dict[str, Any]) -> None:
    """Web and worker starting together on a fresh uploads volume raced on Docker's copy of the
    image's folder into it (CI 04.12.2026): the worker waits for a healthy web."""
    worker = services(config)["worker"]
    assert worker["depends_on"]["web"]["condition"] == "service_healthy"


BACKUP_SH = ROOT / "deploy" / "prod" / "backup" / "backup.sh"


def test_the_dump_the_manifest_and_the_stored_files_share_one_snapshot() -> None:
    """One read-only transaction exports the snapshot, pg_dump imports it, and the list of stored
    files and the manifest are read in that transaction before its COMMIT. The live check is the
    drill (tools/ci/backup_drill.sh, CI job prod-stack)."""
    script = BACKUP_SH.read_text("utf-8")
    begin = script.index("BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;")
    assert script.index("pg_export_snapshot()") > begin
    dump = script.index('pg_dump --format=custom --no-password --snapshot="$snapshot"')
    files = script.index("FROM logistics_audit.import_file")
    manifest = script.index("'row_counts'")
    assert begin < dump < files < manifest < script.index("COMMIT;")
    # A stored file of the snapshot missing from the archive fails the copy.
    assert "stored file(s) of the database are not in the uploads archive" in script


def test_no_plain_text_of_a_copy_lands_on_a_disk() -> None:
    """The stream itself is run in tests/unit/test_backup_run.py: age gets the dump, and only the
    four files of a copy stay. Here: nothing writes a dump or an archive to a file of its own."""
    script = BACKUP_SH.read_text("utf-8")
    assert "umask 077" in script
    assert script.count("| age --encrypt") == 2
    assert not re.search(r"pg_dump [^\n]*(--file|-f )", script)
    assert "-cvf - ." in script
    # Pieces of a run that was cut off are removed before the next one starts.
    assert 'for old in "$root"/.work-*; do' in script


def test_rclone_never_reads_the_destination() -> None:
    """Write-only credentials (Q-30): no listing, no HEAD before, on or after the upload. The live
    check is tools/ci/write_only_s3.sh; the arguments rclone gets, tests/unit/test_backup_run.py."""
    script = BACKUP_SH.read_text("utf-8")
    calls = re.findall(r"^\s*rclone [^\n]*", script, re.MULTILINE)
    assert calls == [
        "  rclone copy --no-check-dest --s3-no-check-bucket --s3-no-head --s3-no-head-object \\"
    ]


def test_releases_belong_to_root_and_switch_atomically() -> None:
    release = (SERVER / "release.sh").read_text("utf-8")
    assert 'if [ "$(id -u)" -ne 0 ]; then' in release
    assert "a release is never overwritten" in release
    assert "--no-same-owner --no-same-permissions" in release
    assert "chown -R root:root" in release and "chmod -R go-w" in release
    assert 'mv -T "$base/platform.next" "$base/platform"' in release
    assert "^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$" in release


def test_the_runbook_rolls_back_without_the_migrator() -> None:
    """A rollback starts the old web and worker only: the old migrator would refuse the newer
    schema revision (review of Gate 5)."""
    runbook = (ROOT / "docs" / "RUNBOOK.md").read_text("utf-8")
    assert "release.sh switch <прежний тег>" in runbook
    assert "kc up -d --no-deps --wait web worker" in runbook
    # A restore checks the copy first and streams the decrypted dump, never stores it.
    assert "restore_drill.py --copy <папка копии> --check-only" in runbook
    assert "pg_restore -U postgres -d kts --exit-on-error < ~/restore.pipe" in runbook
