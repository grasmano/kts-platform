# Ревью Codex: wp2-security-verify-7

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 17:45 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-sol` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-28-wp2-security-verify-7-request.md` |
| База | 9ffbe4f (9ffbe4f) |
| Файлов в снимке | 173; изменений относительно базы: 97 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 49%] ........................................................................ [ 74%] ........................................................................ [ 99%] ..                                                                       [100%] 290 passed in 137.93s (0:02:17) |
| **Вердикт** | **APPROVED WITH NOTES** (explicit) |

## Результат

№1 — PARTIALLY RESOLVED: случай со стилями из прошлого ревью закрыт, но не все сочетания ролей ограничены вовремя. №2 и №3 — PARTIALLY RESOLVED: тесты проверяют порядок отказа и бюджеты на обычном XML, но SAX и openpyxl по-разному распознают границы `si` и `row`. Все оставшиеся [P1] относятся к ресурсам XLSX и по решению владельца переносятся в WP3 с проверкой до подключения первого маршрута загрузки; для WP2 они не блокируют закрытие.

VERDICT: APPROVED WITH NOTES

Full review comments:

- [P1] Учитывайте роли листов диаграмм и их зависимостей — <snapshot>/app/core/files.py:202-209
  Если ZIP-часть одновременно служит обычным листом и листом диаграмм, `_load_book` освобождает её от лимита 5 МиБ, хотя `read_chartsheet()` читает её целиком. Та же проблема возникает, когда часть обычного листа или общих строк используется как зависимость листа диаграмм, которую openpyxl читает целиком. Тесты проверяют лист диаграмм отдельно и совмещение ролей для `xl/styles.xml`, но не эти случаи. Применяйте самый строгий лимит по всем ролям ([HANDOFF.md:28](docs/HANDOFF.md#L28)).

- [P1] Применяйте лимит 5 МиБ до чтения общих строк — <snapshot>/app/core/files.py:176-180
  Если манифест указывает как таблицу общих строк часть с фиксированным именем, которую openpyxl также читает целиком, `read_strings()` начинает разбирать её с лимитом 40 МиБ: проверка `READ_WHOLE_BY_NAME` выполняется только после этого вызова. Отклонение файла на следующем этапе не ограничивает уже выполненный разбор. Проверяйте известную строгую роль до `read_strings()` ([HANDOFF.md:28–30](docs/HANDOFF.md#L28-L30)).

- [P1] Сопоставляйте `si` и `row` с учётом пространства имён — <snapshot>/app/core/files.py:292-297
  SAX-проверка запускается вовремя, но считает единицей любой `si` или `row` по локальному имени. `read_string_table()` и `WorkSheetParser.parse()` очищают узлы этих типов только в пространстве имён SpreadsheetML. Поэтому узлы с теми же именами в другом пространстве имён выводят свои поддеревья из общего бюджета элементов вне единиц, хотя openpyxl продолжает держать их в памяти. Тесты покрывают обычные `si` и `row`, но не это расхождение. Сопоставляйте полные имена XML, как делает openpyxl ([HANDOFF.md:29–31](docs/HANDOFF.md#L29-L31)).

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
- `docs/reviews/2026-11-28-wp2-security-verify-5.md`
- `docs/reviews/2026-11-28-wp2-security-verify-5-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-6.md`
- `docs/reviews/2026-11-28-wp2-security-verify-6-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-7-request.md`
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