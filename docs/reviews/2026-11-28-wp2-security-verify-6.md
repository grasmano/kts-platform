# Ревью Codex: wp2-security-verify-6

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 16:46 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-sol` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-28-wp2-security-verify-6-request.md` |
| База | 9ffbe4f (9ffbe4f) |
| Файлов в снимке | 171; изменений относительно базы: 95 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 25%] ........................................................................ [ 50%] ........................................................................ [ 76%] ....................................................................     [100%] 284 passed in 104.16s (0:01:44) |
| **Вердикт** | **NEEDS OWNER DECISION** (explicit) |

## Результат

P1 №1 — PARTIALLY RESOLVED: двойная роль обходит лимит; P1 №2 — RESOLVED: SAX-счётчик не строит дерево, а тест измеряет его память на 500 000 потомках; P1 №3 — RESOLVED для перечисленных этапов: тесты изолируют превышенный лимит и проверяют порядок отказа; P2 №1 — RESOLVED: одноаргументная блокировка принимает знаковый 64-битный ключ, а тест проверяет ID 1, 2 147 483 648 и 9 223 372 036 854 775 807. Указанные 284 теста повторно не запускались; перенос проверки ресурсов XLSX пока не утверждён ([HANDOFF.md:10–13](docs/HANDOFF.md#L10-L13)). Вопрос владельцу: оставить WP2 открытым до исправления или утвердить перенос в WP3 с обязательной проверкой до подключения загрузок (рекомендую перенос)?
VERDICT: NEEDS OWNER DECISION

Full review comments:

- [P1] Применяйте строгий лимит к частям XLSX с несколькими ролями — <snapshot>\app\core\files.py:163-166
  P1 №1 — PARTIALLY RESOLVED. Отдельный лист диаграмм теперь ограничен, но попадание ZIP-члена в `streamed` или `strings_path` освобождает его от лимита 5 МиБ, даже если openpyxl читает тот же член целиком в другой роли. Например, `apply_stylesheet()` читает `xl/styles.xml` независимо от того, указан ли этот путь ещё и как цель связи листа. Применяйте самый строгий лимит из всех ролей части и добавьте тест, проверяющий отказ до чтения целиком. [HANDOFF.md:25–27](docs/HANDOFF.md#L25-L27)

- [P1] Ограничьте сложность XML общих строк до read_strings — <snapshot>\app\core\files.py:149-155
  Новая находка: SAX-подсчёт больше не строит дерево, но проверяет только число `si`. В openpyxl 3.1.5 следующий шаг, `read_strings()`, строит дерево и очищает `si` только после разбора всех его потомков. Поэтому часть в пределах 40 МиБ даже с одной общей строкой может исчерпать память контейнера; тест на 500 000 дочерних элементов вызывает только `_count_elements()` и не проверяет этот этап. Ограничьте общее число XML-элементов до `read_strings()` и проверьте порядок отказа. [HANDOFF.md:40–42](docs/HANDOFF.md#L40-L42)

- [P1] Проверяйте сложность XML листа до открытия в openpyxl — <snapshot>\app\core\files.py:170-171
  Новая находка: `read_worksheets()` создаёт `ReadOnlyWorksheet`, который сразу ищет размеры листа через `iterparse`, ещё до SAX-проверки в `_check_sheets_and_rows()`. Если размеры не указаны и перед данными листа много XML-элементов, `clear()` не удаляет уже разобранные элементы из родителя: дерево может исчерпать память ещё до подсчёта строк. Проверяйте число строк и общий бюджет XML-элементов до создания объекта листа. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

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
- `docs/reviews/2026-11-28-wp2-security-verify-6-request.md`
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