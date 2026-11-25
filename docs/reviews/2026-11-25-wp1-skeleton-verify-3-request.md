# Фокус проверочного ревью WP1, цикл 3 (запуск — только с разрешения владельца)

Проверяются только находки из `docs/reviews/2026-11-25-wp1-skeleton-verify-2.md`. Пункты 1–6
там закрыты.

## [P1] Откат работы, если статус `succeeded` не записан
Ревью: если задачу закрыли в другом месте (восстановление брошенной после обрыва соединения с
блокировкой), `_mark_succeeded()` обновлял ноль строк, а результат обработчика сохранялся.

- Код: `app/core/jobs/runner.py` (`_mark_succeeded` требует ровно одну строку, иначе
  `AppError(E1010)` и откат).
- Тест: `tests/integration/test_jobs.py`
  (`test_work_is_rolled_back_when_the_job_was_closed_meanwhile`).

## [P2] Подтверждение модели и effort только по заголовку CLI
- Где: `tools/codex_review.ps1`. Разбирается только блок между первыми двумя строками `--------`.
- Заметка: `codex exec review` (CLI 0.172.0) не выводит строку «tokens used», это записывается
  явно.

## [P2] Параметр `dbname` в контрольном URL
- Где: `tests/integration/test_migrations.py` (`difference_update_query(["dbname"])`).
