# Ревью Codex: wp2-security-verify-5

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 15:30 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-sol` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-28-wp2-security-verify-5-request.md` |
| База | 9ffbe4f (9ffbe4f) |
| Файлов в снимке | 169; изменений относительно базы: 93 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 26%] ........................................................................ [ 52%] ........................................................................ [ 78%] ...........................................................              [100%] 275 passed in 108.57s (0:01:48) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

P1 №1 — RESOLVED: дочерний `ContentType` проверяется, а разобранные `Default` и `Override` перепроверяются; P1 №3 — RESOLVED: тест подтверждает откат сброса второй учётной записи при ошибке журнала и сохранение первого сброса вместе с событием; прежний P2 №1 — RESOLVED: выпуск и использование ссылки берут одну блокировку до блокировки строк, и тест подтверждает ожидание обоих запросов. P1 №2 — PARTIALLY RESOLVED: не все части, читаемые целиком, ограничены до загрузки, а тесты не подтверждают порядок проверок для каждого этапа. Предоставленный прогон из 275 тестов не перезапускал.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Ограничьте части XLSX, которые openpyxl читает целиком — <snapshot>\app\core\files.py:159-162
  P1 №2 — PARTIALLY RESOLVED. В `_load_book()` все цели `find_sheets()` освобождаются от лимита 5 МиБ, но openpyxl 3.1.5 даже в `read_only` читает листы диаграмм целиком через `read_chartsheet()`. Связанные части диаграмм тоже читаются целиком, а проверка по суффиксу `.xml` или `.rels` не гарантирует, что они попадут под лимит. Проверяйте размер по фактическому способу чтения части, до её загрузки. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P1] Освобождайте XML-узлы при подсчёте общих строк — <snapshot>\app\core\files.py:219-224
  Новый предварительный проход по таблице общих строк может исчерпать память ещё до `read_strings()`: `element.clear()` очищает содержимое узла, но родитель сохраняет ссылку на сам узел. При большом числе дочерних элементов, не учитываемых лимитом `si`, размер дерева растёт даже в пределах лимита 40 МиБ на исходный XML. Удаляйте обработанные узлы из дерева либо считайте события без построения дерева. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P1] Проверьте порядок отказа для каждого этапа загрузки XLSX — <snapshot>\tests\unit\test_files.py:475-484
  Тест проверяет отказ до `apply_stylesheet`, но остаётся зелёным, если перенести проверку общих строк после `read_strings()`. В сценарии `MAX_PART_BYTES=100` проверка останавливается на `xl/workbook.xml` (158 байт), поэтому удаление проверки связей книги (241 байт) или стилей (2657 байт) тоже не ломает тест. Проверяйте каждый лимит отдельно и подтверждайте, что соответствующий этап чтения не начался. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P2] Поддержите 64-битные ID в блокировке ссылок — <snapshot>\app\core\auth\service.py:102-104
  Новая блокировка вызывает двухаргументный `pg_advisory_xact_lock(integer, integer)`, хотя `User.id` объявлен как `BigInteger` (`app/core/auth/models.py:47`). Для ID больше 2 147 483 647 PostgreSQL не подберёт перегрузку: выпуск и использование ссылки завершатся ошибкой, а `reset-mfa --all` остановится на этой учётной записи. Используйте ключ блокировки, поддерживающий полный диапазон ID.

<details><summary>Состав снимка</summary>

- `.claude/commands/review-codex.md`
- `.claude/review-prompts/codex-gate-review.md`
- `.claude/review-prompts/codex-verify-review.md`
- `.claude/settings.json`
- `.dockerignore`
- `.env.example`
- `.gitattributes`
- `.github/workflows/ci.yml`
- `.gitignore`
- `.pre-commit-config.yaml`
- `AGENTS.md`
- `app/__init__.py`
- `app/catalog/__init__.py`
- `app/cli.py`
- `app/core/__init__.py`
- `app/core/audit/__init__.py`
- `app/core/audit/journal.py`
- `app/core/audit/models.py`
- `app/core/auth/__init__.py`
- `app/core/auth/deps.py`
- `app/core/auth/models.py`
- `app/core/auth/permissions.py`
- `app/core/auth/service.py`
- `app/core/config.py`
- `app/core/db.py`
- `app/core/errors.py`
- `app/core/files.py`
- `app/core/i18n/__init__.py`
- `app/core/i18n/en.json`
- `app/core/i18n/ru.json`
- `app/core/jobs/__init__.py`
- `app/core/jobs/models.py`
- `app/core/jobs/runner.py`
- `app/core/language.py`
- `app/core/logging.py`
- `app/core/middleware.py`
- `app/core/modules.py`
- `app/core/security/common-passwords.txt`
- `app/core/security/passwords.py`
- `app/core/security/tokens.py`
- `app/core/security/totp.py`
- `app/core/settings_store.py`
- `app/core/types.py`
- `app/core/web/__init__.py`
- `app/core/web/account_routes.py`
- `app/core/web/admin_routes.py`
- `app/core/web/auth_routes.py`
- `app/core/web/forms.py`
- `app/core/web/pages.py`
- `app/core/web/routes.py`
- `app/core/web/static/css/app.css`
- `app/core/web/static/css/tokens.css`
- `app/core/web/static/js/app.js`
- `app/core/web/static/js/theme-init.js`
- `app/core/web/static/vendor/bootstrap/css/bootstrap.min.css`
- `app/core/web/static/vendor/bootstrap/js/bootstrap.bundle.min.js`
- `app/core/web/static/vendor/bootstrap/LICENSE`
- `app/core/web/templates/_forms.html`
- `app/core/web/templates/access.html`
- `app/core/web/templates/account.html`
- `app/core/web/templates/admin_audit.html`
- `app/core/web/templates/admin_errors.html`
- `app/core/web/templates/admin_link.html`
- `app/core/web/templates/admin_settings.html`
- `app/core/web/templates/admin_user.html`
- `app/core/web/templates/admin_user_new.html`
- `app/core/web/templates/admin_users.html`
- `app/core/web/templates/base.html`
- `app/core/web/templates/enroll.html`
- `app/core/web/templates/error.html`
- `app/core/web/templates/home.html`
- `app/core/web/templates/login.html`
- `app/core/web/templates/login_mfa.html`
- `app/core/web/templates/recovery_codes.html`
- `app/integrations/__init__.py`
- `app/integrations/erply/__init__.py`
- `app/main.py`
- `app/modules/__init__.py`
- `app/modules/logistics_audit/__init__.py`
- `app/modules/supply_planner/__init__.py`
- `app/modules/supply_planner/domain/__init__.py`
- `app/modules/supply_planner/services/__init__.py`
- `app/worker.py`
- `CLAUDE.md`
- `compose.yml`
- `deploy/dev/initdb/01-test-database.sql`
- `deploy/dev/initdb/02-app-login.sh`
- `Dockerfile`
- `docs/ACCEPTANCE_V1.md`
- `docs/AI_DEVELOPMENT_WORKFLOW.md`
- `docs/AI_PROJECT_BRIEF.md`
- `docs/ARCHITECTURE.md`
- `docs/audit/LOGISTICS_AUDITOR_AUDIT.md`
- `docs/DECISIONS.md`
- `docs/discovery/ERPLY_DISCOVERY.md`
- `docs/HANDOFF.md`
- `docs/OPEN_QUESTIONS_TRIAGE.md`
- `docs/OUT_OF_SCOPE.md`
- `docs/PROJECT_CONTEXT.md`
- `docs/reviews/2026-11-22-drafts-review-1.md`
- `docs/reviews/2026-11-22-drafts-review-2.md`
- `docs/reviews/2026-11-24-gate0-main.md`
- `docs/reviews/2026-11-24-gate0-verify-1.md`
- `docs/reviews/2026-11-24-gate0-verify-2.md`
- `docs/reviews/2026-11-24-gate0-verify-2-request.md`
- `docs/reviews/2026-11-24-gate0-verify-3-request.md`
- `docs/reviews/2026-11-25-gate0-verify-3.md`
- `docs/reviews/2026-11-25-gate0-verify-4.md`
- `docs/reviews/2026-11-25-gate0-verify-4-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-2.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-2-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-3.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-3-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-request.md`
- `docs/reviews/2026-11-25-wp2-security.md`
- `docs/reviews/2026-11-25-wp2-security-request.md`
- `docs/reviews/2026-11-25-wp2-security-verify.md`
- `docs/reviews/2026-11-25-wp2-security-verify-2-request.md`
- `docs/reviews/2026-11-25-wp2-security-verify-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-2.md`
- `docs/reviews/2026-11-28-wp2-security-verify-3.md`
- `docs/reviews/2026-11-28-wp2-security-verify-3-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-4.md`
- `docs/reviews/2026-11-28-wp2-security-verify-4-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-5-request.md`
- `docs/reviews/README.md`
- `docs/SCOPE_V1.md`
- `docs/SECURITY_BASELINE.md`
- `docs/THIRD_PARTY.md`
- `docs/WORK_PLAN.md`
- `migrations/__init__.py`
- `migrations/env.py`
- `migrations/script.py.mako`
- `migrations/versions/0001_core_baseline.py`
- `migrations/versions/0002_core_security.py`
- `pyproject.toml`
- `README.md`
- `requirements.lock`
- `requirements-dev.lock`
- `scripts/discovery/erply_discovery.py`
- `tests/__init__.py`
- `tests/conftest.py`
- `tests/integration/__init__.py`
- `tests/integration/conftest.py`
- `tests/integration/test_account.py`
- `tests/integration/test_auth_flows.py`
- `tests/integration/test_cli.py`
- `tests/integration/test_jobs.py`
- `tests/integration/test_journal.py`
- `tests/integration/test_migrations.py`
- `tests/integration/test_settings_errors.py`
- `tests/integration/test_web_security.py`
- `tests/integration/test_wp2_hardening.py`
- `tests/integration/test_wp2_verify.py`
- `tests/js/app_harness.js`
- `tests/unit/__init__.py`
- `tests/unit/test_deploy_config.py`
- `tests/unit/test_files.py`
- `tests/unit/test_i18n_errors_config.py`
- `tests/unit/test_logging.py`
- `tests/unit/test_process_errors.py`
- `tests/unit/test_third_party.py`
- `tests/unit/test_types.py`
- `tests/unit/test_web_script.py`
- `tests/unit/test_web_shell.py`
- `tools/check.ps1`
- `tools/codex_review.ps1`

</details>