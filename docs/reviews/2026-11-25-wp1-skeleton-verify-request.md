# Фокус проверочного ревью WP1

Проверяются находки из `docs/reviews/2026-11-25-wp1-skeleton.md`. Ниже их формулировки и места
изменений. Закрыты ли они — решает ревьюер.

## [P1]
1. **Округление Decimal через `normalize()`** — `Money()` принимал
   `Decimal('1.230000000000000000000000000001')`. Где смотреть: `app/core/types.py`
   (`significant_fraction_digits`, `StrictNumeric`); `tests/unit/test_types.py`.
2. **Неатомарное схлопывание задач** — параллельные `enqueue()` вставляли дубли. Где смотреть:
   - `app/core/jobs/runner.py` (`enqueue`);
   - `app/core/jobs/models.py` и `migrations/versions/0001_core_baseline.py` (`uq_job_run_queued`);
   - `tests/integration/test_jobs.py` (`test_concurrent_triggers_collapse_into_one_job`).
3. **Ошибки запуска worker и CLI мимо SafeFormatter**. Где смотреть:
   - `app/worker.py` (`run_loop`);
   - `app/cli.py`;
   - `app/core/logging.py` (`sys.excepthook`, `threading.excepthook`);
   - `tests/unit/test_process_errors.py`.
4. **Аудит зависимостей еженедельно, PyPI и OSV**. Где смотреть: `.github/workflows/ci.yml`
   (`schedule`, `pip-audit -s pypi` / `-s osv`); `tools/check.ps1`.
5. **Реестр `THIRD_PARTY.md` с контрольными суммами Bootstrap**. Где смотреть:
   - `docs/THIRD_PARTY.md`;
   - `tests/unit/test_third_party.py`;
   - `.gitattributes` (vendor `-text`).
6. **Переводы без inline `<script>`**. Где смотреть:
   - `app/core/web/templates/base.html` (`data-ui-text`);
   - `app/core/web/static/js/app.js`;
   - `tests/js/app_harness.js`;
   - `tests/unit/test_web_shell.py`.

## [P2] и [P3]
7. **Результат обработчика и статус — одной транзакцией**. Где смотреть: `app/core/jobs/runner.py`
   (`_execute`); `tests/integration/test_jobs.py`
   (`test_handler_work_and_success_status_commit_together`).
8. **Восстановление брошенных задач после возврата БД**. Где смотреть: `app/worker.py`
   (`run_loop`); `tests/unit/test_process_errors.py`
   (`test_worker_loop_survives_outages_and_recovers_after_them`).
9. **Защита от очистки нетестовой базы**. Где смотреть: `tests/conftest.py`
   (`assert_dedicated_test_database`); `tests/integration/test_migrations.py`.
10. **Готовность PostgreSQL по TCP**. Где смотреть: `compose.yml` (healthcheck); `README.md`
    (`--wait`).
11. **Заголовок `Allow` в ответе 405**. Где смотреть: `app/core/errors.py`;
    `tests/unit/test_web_shell.py`.
12. **Веса `Accept-Language`**. Где смотреть: `app/core/i18n/__init__.py` (`negotiate_language`);
    `tests/unit/test_i18n_errors_config.py`.

## Также
- `tools/codex_review.ps1`: сверка фактической модели и усилия по логу CLI, учёт токенов.
- `tests/unit/test_web_shell.py`: поиск `innerHTML`, `eval`, `new Function`, `document.write` в
  своих скриптах (`SECURITY_BASELINE.md` §7).
