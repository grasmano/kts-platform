# Ревью Codex: wp2-security-verify-4

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 15:09 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-sol` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-28-wp2-security-verify-4-request.md` |
| База | 9ffbe4f (9ffbe4f) |
| Файлов в снимке | 167; изменений относительно базы: 91 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 27%] ........................................................................ [ 54%] ........................................................................ [ 81%] .................................................                        [100%] 265 passed in 133.17s (0:02:13) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

RESOLVED: P1 №1 — запоздавшие HTML- и JSON-ответы не меняют cookie; №2–6 — проверяются фактически выбранная книга, номера и физические строки, прежнее регулярное выражение удалено, абсолютная цель читается по точному ZIP-имени; №8 — после успеха счётчики меняются с (2, 2) на (0, 2) в обеих проверенных ветках; P3 №1 — `abcdef` не может совпасть с TOTP. PARTIALLY RESOLVED: P1 №7 — атомарность реализована, но не защищена тестом на сбой; P2 №1 — осталась гонка с только что выпущенной ссылкой; два новых P1 в XLSX также блокируют WP2. Указанные 265 тестов повторно не запускались.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Проверяйте типы содержимого, которые распознаёт openpyxl — <snapshot>\app\core\files.py:97-101
  `_check_content_types()` проверяет только атрибут `ContentType`, но закреплённый openpyxl 3.1.5 также принимает одноимённый дочерний элемент `Override` и использует его значение вместо атрибута. Поэтому файл с объявленным типом `macroEnabled` может пройти проверку как `.xlsx`. Это не означает, что openpyxl выполнит макросы, но нарушает прямой запрет на приём такого файла. Проверяйте разобранные типы либо отклоняйте нестандартную структуру манифеста и добавьте регрессионный тест. [SECURITY_BASELINE.md:272–273](docs/SECURITY_BASELINE.md#L272-L273)

- [P1] Применяйте лимиты XLSX до загрузки содержимого книги — <snapshot>\app\core\files.py:104-107
  `load_workbook()` вызывается до проверки числа листов и строк. Даже в режиме `read_only` openpyxl целиком загружает таблицу общих строк в память и разбирает стили до обхода листов. Лимит распакованных байтов не ограничивает память объектов Python, поэтому книга, которую проверка затем отклонит за превышение лимита листов или строк, уже может исчерпать память процесса. Вынесите проверку до полноценной загрузки книги и ограничьте разбор вспомогательных частей. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P1] Проверьте общий откат сброса MFA и записи журнала — <snapshot>\tests\integration\test_wp2_verify.py:535-540
  P1 №7 — PARTIALLY RESOLVED. Код записывает `auth.mfa` в транзакции сброса, в том числе для отключённых учётных записей. Но тест проверяет наличие событий только после успешного завершения всей команды и останется зелёным, если вынести журналирование в отдельную транзакцию. Проверьте, что при ошибке записи события сброс этой учётной записи не фиксируется. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P2] Сериализуйте выпуск и использование ссылок по пользователю — <snapshot>\app\core\auth\service.py:98-104
  P2 №1 — PARTIALLY RESOLVED. Для уже существующего токена порядок согласован, но при двух параллельных сбросах `SELECT … FOR UPDATE` второго сброса может не увидеть ссылку, выпущенную первым после начала этого запроса. Если пользователь начнёт использовать новую ссылку, её обработчик может удерживать токен и ждать пользователя, а второй сброс — удерживать пользователя и ждать тот же токен при отмене ссылок. PostgreSQL прервёт одну транзакцию. Текущий тест покрывает только ранее выданную ссылку; используйте общую для выпуска и использования блокировку по ID пользователя.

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
- `docs/reviews/2026-11-28-wp2-security-verify-4-request.md`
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