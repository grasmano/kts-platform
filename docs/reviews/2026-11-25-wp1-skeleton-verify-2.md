# Ревью Codex: wp1-skeleton-verify-2

| Поле | Значение |
|---|---|
| Дата | 2026-11-25 18:08 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-sol` и `high` |
| Токены | не найдено в логе CLI |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-25-wp1-skeleton-verify-2-request.md` |
| База | HEAD (e3c9daa) |
| Файлов в снимке | 106; изменений относительно базы: 78 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 69%] ................................                                         [100%] 104 passed in 15.82s |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

1 — RESOLVED: литерал совпадает с предикатом индекса в миграции, тест принуждает generic plan; 2 — RESOLVED: шаблон без U+0008 распознаёт все пять запрещённых примеров и пропускает безопасный; 3 — RESOLVED: PyPI-аудит dev lock добавлен в CI и локальную проверку; 4 — RESOLVED для исходного сбоя с исключением: тест подтверждает откат; 5 — RESOLVED: `_finish` и восстановление не меняют завершённую строку; 6 — RESOLVED: 4302 дробных разряда минус 4300 хвостовых нулей дают 2; 7 — PARTIALLY RESOLVED: совпадение вне заголовка CLI может засчитать запуск; 8 — PARTIALLY RESOLVED: параметры сохраняются, но `dbname` может переопределить контрольную БД. Блокирует новая [P1]: результат сохраняется, даже если обновление статуса не затронуло ни одной строки; полный прогон тестов не повторял.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Откатывайте работу, если статус `succeeded` не записан — <snapshot>/app/core/jobs/runner.py:254-257
  Если соединение с advisory lock оборвалось, а транзакция обработчика осталась живой, другой воркер может отметить задачу как `failed` при восстановлении. Тогда `_mark_succeeded()` обновит ноль строк, но `_execute()` сохранит результат обработчика и запишет `job.succeeded`, хотя в журнале задача останется неуспешной ([CORE-11](docs/SCOPE_V1.md#L50)). Требуйте обновления ровно одной строки перед `commit()` и добавьте тест на этот сценарий: текущий тест проверяет исключение, а не обновление без совпадений.

- [P2] Подтверждайте модель и effort только по заголовку CLI — <snapshot>/tools/codex_review.ps1:223-225
  Если версия CLI не выводит одно из полей в служебном заголовке, поиск по всему `$rawText` всё равно может принять совпадающую строку из текста ревью или вывода команды за подтверждение. Ограничьте разбор служебным заголовком CLI и отклоняйте запуск, если требуемого поля там нет ([порядок подтверждения модели](docs/AI_DEVELOPMENT_WORKFLOW.md#L55-L59)).

- [P2] Меняйте имя БД и в параметре `dbname` тестового URL — <snapshot>/tests/integration/test_migrations.py:69-70
  Если `KTS_TEST_DATABASE_URL` задаёт имя базы через `?dbname=kts_test`, диалект psycopg берёт это значение поверх имени из пути. Поэтому `.set(database="postgres")` всё равно подключит тест к `kts_test`: защита закономерно разрешит эту базу, и проверка упадёт, так и не проверив отказ для имени без `_test`. Уберите переопределение `dbname` из контрольного URL, сохранив остальные параметры.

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
- `app/core/config.py`
- `app/core/db.py`
- `app/core/errors.py`
- `app/core/i18n/__init__.py`
- `app/core/i18n/en.json`
- `app/core/i18n/ru.json`
- `app/core/jobs/__init__.py`
- `app/core/jobs/models.py`
- `app/core/jobs/runner.py`
- `app/core/logging.py`
- `app/core/modules.py`
- `app/core/types.py`
- `app/core/web/__init__.py`
- `app/core/web/routes.py`
- `app/core/web/static/css/app.css`
- `app/core/web/static/css/tokens.css`
- `app/core/web/static/js/app.js`
- `app/core/web/static/js/theme-init.js`
- `app/core/web/static/vendor/bootstrap/css/bootstrap.min.css`
- `app/core/web/static/vendor/bootstrap/js/bootstrap.bundle.min.js`
- `app/core/web/static/vendor/bootstrap/LICENSE`
- `app/core/web/templates/base.html`
- `app/core/web/templates/home.html`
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
- `docs/reviews/2026-11-25-wp1-skeleton-verify-2-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-request.md`
- `docs/reviews/README.md`
- `docs/SCOPE_V1.md`
- `docs/SECURITY_BASELINE.md`
- `docs/THIRD_PARTY.md`
- `docs/WORK_PLAN.md`
- `migrations/__init__.py`
- `migrations/env.py`
- `migrations/script.py.mako`
- `migrations/versions/0001_core_baseline.py`
- `pyproject.toml`
- `README.md`
- `requirements.lock`
- `requirements-dev.lock`
- `scripts/discovery/erply_discovery.py`
- `tests/__init__.py`
- `tests/conftest.py`
- `tests/integration/__init__.py`
- `tests/integration/test_jobs.py`
- `tests/integration/test_migrations.py`
- `tests/js/app_harness.js`
- `tests/unit/__init__.py`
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