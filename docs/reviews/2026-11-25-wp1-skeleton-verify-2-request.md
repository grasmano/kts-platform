# Фокус проверочного ревью WP1, цикл 2 (запуск — только с разрешения владельца)

Проверяются только находки из `docs/reviews/2026-11-25-wp1-skeleton-verify.md`. Пункты 1, 3, 5,
6 и 8–12 исходного списка там закрыты. Ниже формулировки и места изменений.

## [P1]
1. **Предикат `ON CONFLICT` под generic plan**. Предикат `status = $n` не сопоставлялся с
   частичным индексом.
   - Код: `app/core/jobs/models.py` (`QUEUED_PREDICATE` — общий для индекса и `ON CONFLICT`),
     `app/core/jobs/runner.py` (`enqueue`).
   - Тест: `tests/integration/test_jobs.py` (`test_enqueue_works_under_generic_prepared_plans`).
2. **Границы слова в проверке JavaScript**. В шаблоне стояли символы U+0008.
   - Тест: `tests/unit/test_web_shell.py` (`FORBIDDEN_JS`, `test_forbidden_js_pattern_*`).
3. **PyPI-аудит dev lock-файла**.
   - Где: `.github/workflows/ci.yml`, `tools/check.ps1`.
4. **Откат результата при сбое записи статуса**.
   - Код: `app/core/jobs/runner.py` (`_mark_succeeded`).
   - Тест: `tests/integration/test_jobs.py`
     (`test_failure_while_writing_success_rolls_the_work_back`).

## [P2]
5. **Не перезаписывать завершённую задачу**: `_finish` и восстановление брошенных задач меняют
   только строки со статусом `running`.
   - Код: `app/core/jobs/runner.py` (`_finish`, `recover_abandoned`).
   - Тест: `test_a_finished_job_is_not_overwritten_by_a_late_failure`.
6. **Хвостовые нули без `int()`**.
   - Код: `app/core/types.py` (`significant_fraction_digits`).
   - Тест: `tests/unit/test_types.py` (4300 нулей).
7. **Ревью без подтверждения модели и effort не засчитывается**.
   - Где: `tools/codex_review.ps1`; сырой лог CLI — локально в `.codex/review-logs/`, вне Git.
8. **Параметры подключения в тесте защиты БД**.
   - Где: `tests/integration/test_migrations.py` (`make_url(...).set(database=...)`).
