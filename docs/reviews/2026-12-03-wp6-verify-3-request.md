# Узкая проверка исправлений по короткой проверке WP6 — запрос

Короткая проверка: `docs/reviews/2026-12-03-wp6-verify-2.md` (Astra, high; NEEDS OWNER DECISION:
5 [P1], 2 [P2]). Решение владельца 03.12.2026 (D-67, вариант 1): исправить адресно и проверить на
Astra **только дифф этих исправлений** (база — `48e0a69`, коммит перед ними) и только находки
этой таблицы; новые находки — лишь внесённые самими исправлениями. Тесты:
`tests/unit/test_sp_review_verify.py` (U) и `tests/integration/test_supply_planner_review_verify.py`
(I), раздел «the narrow check of the verify fixes».

| # | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | Ручная часть на исчерпанный резерв сохраняется и молча игнорируется | `domain/needs.allocate`: ручная часть > 0 при отсутствии открытых кандидатов — `ValueError`; сервис отвечает отказом до записи | U `a_manual_part_on_a_reserve_shipped_in_full_is_refused`; I `a_part_on_a_reserve_shipped_in_full_is_refused_before_saving` |
| 2 | Параллельные распределения одного SKU | `services/needs.allocate`: `pg_advisory_xact_lock` по товару до чтения и проверки, до конца транзакции | I `two_planners_allocating_one_product_go_one_after_the_other` (два соединения) |
| 3 | Просроченная потребность при неизвестном остатке задействует Q-32-E | `pipeline.compute`: при `physical=None` — только пометка `overdue_need`, без правила и переноса | U `an_overdue_need_with_unknown_stock_engages_no_rule` |
| 4 | Отбор немедленных прогонов по id, порядок по старту | `run._current_ids` и `previous_result`: один критерий — (`started_at`, id прогона) | I `an_immediate_run_with_a_smaller_id_but_a_later_start_stays_current` |
| 5 | Версия алгоритма не изменена | `pipeline.ALGORITHM = "wp6-3"` | U `the_algorithm_version_names_the_changed_results` |
| P2 | Токен формы при 404 | `card._change`: при `missing` — откат savepoint с токеном | I `a_form_answered_not_found_can_be_corrected_and_sent_again` |
| P2 | Тест округления на равных при точности 28 числах | точные строковые литералы `…0000001` → `…000001` | U `rounding_to_a_tiny_multiple_of_a_huge_value_ends_exactly` |
