# KTS Platform

Internal web platform of KTS: shared sign-in, permissions, settings and security for the
modules Supply Planner (Thermex, with Orders and Containers) and Logistics Invoice Audit.
Project documents are in Russian; start with `AGENTS.md` and `docs/HANDOFF.md`.

Status: **Gate 5 (production and handover).** Gates 0–4 are closed; the production stack, backups
and the runbook are ready, the server is set up by the owner (`docs/RUNBOOK.md`). The development
server listens on 127.0.0.1 only.

## Documents

| Document | For |
|---|---|
| `docs/guides/supply-planner-user.md` | Users of Supply Planner and orders |
| `docs/guides/logistics-audit-operator.md` | Users of the logistics invoice audit |
| `docs/guides/platform-admin.md` | Platform and module administrators (in the browser) |
| `docs/RUNBOOK.md`, `docs/SERVER_CHECKLIST.md` | Server: install, release, backups, keys, restore, incidents |
| `docs/DATA_SCHEMA.md`, `docs/DATA_SCHEMA_TABLES.md` | The data: schemas, tables, roles, secrets, personal data, retention |
| `docs/ARCHITECTURE.md`, `docs/SECURITY_BASELINE.md` | Design and security requirements |
| `docs/SCOPE_V1.md`, `docs/ACCEPTANCE_V1.md`, `docs/OUT_OF_SCOPE.md` | Requirements, acceptance scenarios, what is outside V1 |

`docs/DATA_SCHEMA_TABLES.md` is generated: after a change of the models run
`python tools/handover/schema_doc.py` (a test fails while the file is out of date).

**Handover package:** `python tools/handover/handover_package.py [--ref <tag>]` builds
`var/handover/kts-platform-<commit>.zip` from a commit of Git only, with the forbidden path and
secret checks of the review snapshot, and a manifest with the SHA-256 of every file. Internal
working material is left out unless `--include-internal` is given: the AI development process
and its reviews (`AGENTS.md`, `docs/HANDOFF.md`, `docs/reviews/` …), internal estimates and hours
(`docs/WORK_PLAN.md` …), the decision log `docs/DECISIONS.md` and internal analyses.

## Development

Requirements: Python 3.12, Docker Desktop, Node (for the shell script tests).

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes --no-deps -r requirements-dev.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\pre-commit install          # gitleaks (Docker) and ruff before each commit

docker compose up -d --wait postgres      # dev database and the kts_test database
.venv\Scripts\python -m pytest            # database tests fail, not skip, without it
powershell -ExecutionPolicy Bypass -File tools/check.ps1   # all mandatory checks, as in CI

# Once per machine: two dev-only keys, kept for good in your user environment (never committed).
# Without the TOTP key the web container stops at start. Data saved with a key cannot be read with
# another one: second factors (TOTP key) and integration credentials (D-64). Skip a line whose
# variable is already set, then open a new shell (in VS Code: restart VS Code).
[Environment]::SetEnvironmentVariable("KTS_DEV_TOTP_KEYS", "dev1:" + (.venv\Scripts\python -c "from app.core.security.totp import new_key; print(new_key())"), "User")
[Environment]::SetEnvironmentVariable("KTS_DEV_SECRET_KEYS", "dev1:" + (.venv\Scripts\python -c "from app.core.security.totp import new_key; print(new_key())"), "User")
docker compose up -d --build              # migrate, web on http://127.0.0.1:8800, worker
docker compose exec web python -m app.cli create-admin --login admin --name "Admin"
```

The last command prints a one-time link: open it, set a password, scan the QR code with an
authenticator app. There is no other way in: no default password, no sign-in without a second
factor.

- Settings come only from `KTS_` environment variables (`app/core/config.py`); the project
  `.env` is not read by the application.
- Migrations: `python -m app.cli migrate` (the `migrate` service runs it in Compose).
- Dependencies: edit `pyproject.toml`, then regenerate both lock files with hashes:
  `pip-compile --generate-hashes --strip-extras --allow-unsafe -o requirements.lock pyproject.toml`
  and the same with `--extra dev -o requirements-dev.lock`.
- Independent review: `tools/codex_review.ps1` (see `docs/AI_DEVELOPMENT_WORKFLOW.md`).

## Erply discovery (pre-platform utility)

1. Copy `.env.example` to `.env` and set the three supplied Erply credentials locally.
2. Run `python scripts/discovery/erply_discovery.py` from the repository root.
3. Review `docs/discovery/ERPLY_DISCOVERY.md`.

The script has a fixed allow-list of Erply retrieval requests. It cannot call a create, update,
or delete API request. It writes only a sanitized Markdown report. Do not commit `.env`, reports
containing manually added sensitive details, or API response dumps. The platform's own Erply
client is built in WP4 under a separate read-only user (D-48).
