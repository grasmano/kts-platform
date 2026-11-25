# Ревью Codex: wp1-skeleton-verify

| Поле | Значение |
|---|---|
| Дата | 2026-11-25 10:32 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`); Codex CLI 0.172.0; по логу CLI: gpt-6.2-sol |
| Токены | не найдено в логе CLI |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-25-wp1-skeleton-verify-request.md` |
| База | HEAD (e3c9daa) |
| Файлов в снимке | 104; изменений относительно базы: 75 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 76%] ......................                                                   [100%] 94 passed in 7.79s |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

WP1 пока не проходит проверочное ревью: остаются блокеры в очереди, аудите зависимостей и защитных тестах.

1. RESOLVED — у исходного Decimal 31 значащая цифра, 30 дробных разрядов и ненулевая последняя цифра; `Money()` отклоняет его, тогда как `normalize()` при стандартном контексте давал `1.23`
2. PARTIALLY RESOLVED — уникальный индекс исключает дубли, но `enqueue()` может упасть при generic plan
3. RESOLVED — сбой миграции, ошибки цикла worker и необработанные исключения после настройки логирования проходят через `SafeFormatter`
4. PARTIALLY RESOLVED — расписание и обе базы добавлены, но PyPI не проверяет dev lock-файл
5. RESOLVED — все три SHA-256 Bootstrap пересчитаны и совпадают с реестром; `.gitattributes` сохраняет байты файлов
6. RESOLVED — переводы передаются через `data-ui-text`, JavaScript читает атрибут, inline-блока нет
7. PARTIALLY RESOLVED — успешная запись выполняется одной транзакцией, но тест не отличает её от двух коммитов, а обработка ошибки подтверждения коммита может затереть успех
8. RESOLVED — после ошибки БД цикл повторяет восстановление до возобновления обработки; отдельно отмечена гонка при записи статуса
9. RESOLVED — перед удалением схем проверяется фактическое имя БД и требуется суффикс `_test`
10. RESOLVED — Compose проверяет PostgreSQL по TCP, README использует `--wait`
11. RESOLVED — `POST /healthz` сохраняет `Allow: GET` в ответе 405
12. RESOLVED — в `en;q=0, ru;q=1` английский исключается и выбирается русский; тесты также проверяют разные и равные положительные веса

Полный набор тестов повторно не запускал; 94 успешных теста — результат приложенного прогона.

VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Сделайте предикат `ON CONFLICT` константным — <snapshot>\app\core\jobs\runner.py:98-101
  При выполнении подготовленного `INSERT` с generic plan PostgreSQL не может доказать, что предикат `status = $n` соответствует частичному индексу `WHERE status = 'queued'`, и `enqueue()` завершается ошибкой вместо постановки задачи. Тест с двумя вызовами этот путь не проверяет. Используйте один и тот же статический предикат в индексе и `ON CONFLICT` и добавьте проверку с `plan_cache_mode=force_generic_plan` ([ARCHITECTURE.md §7](docs/ARCHITECTURE.md#L204-L206)).

- [P1] Восстановите границы слова в проверке JavaScript — <snapshot>\tests\unit\test_web_shell.py:83-83
  В регулярном выражении записаны символы U+0008, а не `\b`. Проверил шаблон на обычных вызовах: он пропускает `innerHTML`, `outerHTML`, `eval(...)` и `new Function(...)`; из запрошенных проверок работает только `document.write(...)`. Восстановите границы слова и проверьте, что защитный тест действительно отклоняет запрещённые конструкции ([SECURITY_BASELINE.md §7](docs/SECURITY_BASELINE.md#L240-L244)).

- [P1] Проверяйте dev-зависимости также по базе PyPI — <snapshot>\.github\workflows\ci.yml:55-59
  Еженедельный запуск добавлен, но CI и `tools/check.ps1` проверяют `requirements-dev.lock` только по OSV. Если уязвимость пакета, используемого только в разработке или CI, есть в PyPI, но ещё не появилась в OSV, обе проверки её пропустят. Добавьте PyPI-аудит dev lock-файла в оба сценария ([SECURITY_BASELINE.md §10](docs/SECURITY_BASELINE.md#L297-L302)).

- [P1] Проверьте откат результата при сбое записи статуса — <snapshot>\tests\integration\test_jobs.py:72-78
  `test_handler_work_and_success_status_commit_together` проверяет только нормальное завершение: при двух последовательных коммитах и дочерняя запись, и статус `succeeded` тоже были бы видны после `run_once()`. Вызовите сбой именно при записи `succeeded` после успешной работы обработчика и проверьте, что его запись откатилась; существующий тест ошибки внутри обработчика этого не доказывает ([SCOPE_V1.md, CORE-11](docs/SCOPE_V1.md#L50)).

- [P2] Не перезаписывайте успешную задачу статусом `failed` — <snapshot>\app\core\jobs\runner.py:264-270
  Если PostgreSQL зафиксировал результат и `succeeded`, но соединение оборвалось до получения подтверждения `COMMIT`, обработчик исключения может вызвать `_finish()` через новое соединение. Обновление только по `id` затрёт `succeeded`, хотя работа уже сохранена. Та же проверка нужна при восстановлении: между выборкой `running` и захватом блокировки другой worker может успеть завершить задачу. Переводите в `failed` только запись, которая всё ещё имеет статус `running` ([SCOPE_V1.md, CORE-11](docs/SCOPE_V1.md#L50)).

- [P2] Считайте хвостовые нули без преобразования в `int` — <snapshot>\app\core\types.py:33-37
  При стандартном лимите Python `Decimal('1.23' + '0' * 4300)` равен `1.23` и укладывается в `Money()`, но новая проверка вызывает `ValueError`: коэффициент из 4303 цифр превышает лимит преобразования строки в `int`. Подсчёт хвостовых нулей прямо в кортеже `digits` сохранит точность без этого ограничения ([ARCHITECTURE.md §5.3](docs/ARCHITECTURE.md#L146-L147)).

- [P2] Не засчитывайте ревью без подтверждения модели и effort — <snapshot>\tools\codex_review.ps1:227-234
  Если CLI не вывел одно из полей или изменил формат заголовка, пустое совпадение обходит проверку, и ревью сохраняется с обычным вердиктом. Для effort отчёт при этом показывает запрошенное значение без пометки, что фактическое не подтверждено. Отличайте отсутствие подтверждения от совпадения и не засчитывайте неподтверждённый запуск как проверочное ревью на той же модели ([AI_DEVELOPMENT_WORKFLOW.md](docs/AI_DEVELOPMENT_WORKFLOW.md#L55-L59)).

- [P2] Сохраняйте параметры подключения в тесте защиты БД — <snapshot>\tests\integration\test_migrations.py:66-68
  При `KTS_TEST_DATABASE_URL` с `?sslmode=require` разбиение через `rsplit('/')` отбрасывает параметры подключения, а при `/` внутри значения параметра может вообще не заменить имя БД. На таком тестовом сервере проверка падает на подключении вместо проверки запрета DDL. Разберите URL средствами SQLAlchemy и замените только поле `database`.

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