# Ревью Codex: wp1-skeleton

| Поле | Значение |
|---|---|
| Дата | 2026-11-25 10:18 +02:00 |
| Модель | `gpt-6.2-sol`, effort `high` (профиль `standard`) |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-gate-review.md` |
| Фокус | — |
| База | HEAD (e3c9daa) |
| Файлов в снимке | 99; изменений относительно базы: 69 |
| Тесты | PRE_REVIEW_TESTS=PASS .......................................................................  [100%] 71 passed in 4.06s |
| **Вердикт** | **CHANGES REQUESTED** (derived) |

## Результат

WP1 допускает скрытое округление Decimal и дублирование фоновых задач, а также не выполняет ряд обязательных требований к журналированию и цепочке поставки. Переданный результат прогона — 71 зелёный тест — не покрывает эти сценарии.

Full review comments:

- [P1] Проверяйте точность Decimal без округления — <snapshot>/app/core/types.py:41-47
  `StrictNumeric` проверяет дробную часть через `normalize()`, который округляет по текущему контексту `Decimal`. При стандартной точности `Money()` принимает `Decimal('1.230000000000000000000000000001')`: проверка видит `1.23`, но в PostgreSQL передаётся исходное значение, и `NUMERIC` молча округляет его. Проверяйте исходные цифры без округления и добавьте этот граничный случай в тесты; [ARCHITECTURE.md](docs/ARCHITECTURE.md#L146-L147) прямо запрещает такое округление.

- [P1] Схлопывайте повторные задачи атомарно — <snapshot>/app/core/jobs/runner.py:80-92
  Два параллельных вызова `enqueue()` с одинаковым типом и параметрами могут оба не увидеть запись другой незавершённой транзакции и вставить по задаче. Блокировка worker не убирает дубли: он выполнит их последовательно. Проверка и постановка должны быть атомарными, чтобы несколько триггеров давали один запуск, как требует [ARCHITECTURE.md](docs/ARCHITECTURE.md#L204-L206); текущий тест проверяет только последовательные вызовы.

- [P1] Обрабатывайте ошибки запуска через SafeFormatter — <snapshot>/app/worker.py:39-44
  Если PostgreSQL недоступен при запуске worker, `recover_abandoned()` выбрасывает исключение до входа в защищённый цикл, и Python печатает в stderr исходный текст ошибки драйвера. Аналогично `app.cli migrate` при ошибке миграции только освобождает engine и пропускает исключение наружу. На этих путях процесс должен завершаться с ненулевым кодом, но писать диагностику через `SafeFormatter` без текста исключения и аргументов ([SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md#L352-L357)).

- [P1] Запускайте аудит зависимостей еженедельно — <snapshot>/.github/workflows/ci.yml:5-7
  Workflow запускается только на `push` и `pull_request`, поэтому новая уязвимость закреплённой версии не будет обнаружена в неделю без изменений. Кроме того, единственный вызов `pip-audit` использует источник PyPI по умолчанию и не проверяет OSV отдельно. Добавьте еженедельный запуск аудита с обоими источниками, как требует [SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md#L295-L301).

- [P1] Зафиксируйте контрольные суммы файлов Bootstrap — <snapshot>/app/core/web/templates/base.html:8-8
  Оболочка уже отдаёт локальный Bootstrap, но в снимке нет `THIRD_PARTY.md`: рядом лежит лицензия, однако не зафиксированы версия и контрольные суммы поставляемых CSS и JS. При замене одного из файлов нечем подтвердить, что оба соответствуют заявленной версии. Добавьте требуемую запись в [SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md#L308-L312) предусмотренный реестр `THIRD_PARTY.md`.

- [P1] Передавайте переводы без встроенного тега script — <snapshot>/app/core/web/templates/base.html:44-45
  На каждой странице оболочки переводы передаются через встроенный `<script type="application/json">`. Блок правильно экранирован и не исполняется, но [SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md#L240-L244) отдельно требует передавать данные скриптам через `data-*` или JSON-endpoint, без inline-тега `<script>`. Переведите оболочку на один из разрешённых способов и уберите исключение для JSON-блока из теста.

- [P2] Фиксируйте результат и статус задачи одной транзакцией — <snapshot>/app/core/jobs/runner.py:197-199
  Если процесс остановится после `session.commit()` обработчика, но до отдельного обновления статуса, результат уже сохранён, а после перезапуска `recover_abandoned()` пометит задачу как `E1010`. Повтор такой якобы неуспешной задачи может повторить сохранённые изменения. Статус `succeeded` и изменения обработчика должны фиксироваться вместе, чтобы журнал отражал фактический результат ([SCOPE_V1.md](docs/SCOPE_V1.md#L50)).

- [P2] Восстанавливайте брошенные задачи после возврата БД — <snapshot>/app/worker.py:39-49
  Если PostgreSQL станет недоступен после фиксации `running`, а запись финального статуса завершится ошибкой, цикл worker продолжит работу после паузы, но `run_once()` выбирает только `queued`. После возврата базы задание останется `running` до ручного перезапуска процесса. Запускайте восстановление брошенных задач после восстановления соединения, не трогая задачи, чьи блокировки всё ещё удерживаются.

- [P2] Запретите очистку нетестовой базы из pytest — <snapshot>/tests/conftest.py:42-51
  Если `KTS_TEST_DATABASE_URL` по ошибке указывает на рабочую базу с правами владельца схем, проверка `SELECT 1` проходит, после чего фикстура удаляет схемы платформы через `DROP SCHEMA … CASCADE`. Перед первым DDL проверяйте, что соединение ведёт в специально выделенную тестовую БД, а не просто в доступный PostgreSQL.

- [P2] Проверяйте готовность PostgreSQL по TCP — <snapshot>/compose.yml:19-23
  На первом запуске с пустым томом `pg_isready` без `-h` может увидеть временный сервер инициализации через Unix-сокет. Compose тогда запустит `migrate`, хотя PostgreSQL ещё не принимает TCP-соединения от других контейнеров, и весь запуск может сорваться. Направьте healthcheck на TCP, а в команде README перед pytest дождитесь успешной проверки.

- [P2] Сохраняйте заголовок Allow в ответе 405 — <snapshot>/app/core/errors.py:98-103
  При `POST /healthz` роутер формирует 405 с заголовком `Allow`, но `on_http()` заменяет ответ и теряет заголовок. Клиент получает 405 без обязательного списка разрешённых методов. Сохраните заголовки исходного `HTTPException` при формировании JSON-ответа и добавьте проверку `Allow` в существующий тест.

- [P3] Учитывайте веса в Accept-Language — <snapshot>/app/core/i18n/__init__.py:60-65
  Без cookie `lang` заголовок `Accept-Language: en;q=0, ru;q=1` приводит к английскому интерфейсу: `negotiate_language()` отбрасывает веса и выбирает первое знакомое значение, хотя `q=0` означает, что язык неприемлем. Выбирайте поддерживаемый язык с наибольшим положительным весом.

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
- `docs/reviews/README.md`
- `docs/SCOPE_V1.md`
- `docs/SECURITY_BASELINE.md`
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
- `tests/unit/test_types.py`
- `tests/unit/test_web_script.py`
- `tests/unit/test_web_shell.py`
- `tools/check.ps1`
- `tools/codex_review.ps1`

</details>