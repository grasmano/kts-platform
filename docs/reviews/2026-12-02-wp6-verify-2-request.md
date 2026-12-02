# Короткая проверка исправлений проверочного цикла WP6 — запрос

Проверочный цикл: `docs/reviews/2026-12-02-wp6-verify.md` (Astra, high; 18 [P1], 4 [P2]).
Решение владельца 02.12.2026 (D-67, вариант 1): исправить всё и проверить на Astra **только
дифф этих исправлений** — база `c9a38f1` (коммит перед ними) — и только находки этой таблицы;
новые находки — лишь внесённые самими исправлениями. Решения — D-70, раздел «Исправления по
проверочному циклу WP6». Тесты: `tests/unit/test_sp_review_verify.py` (U) и
`tests/integration/test_supply_planner_review_verify.py` (I).

| # | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | `available`: полностью отгруженный резерв считается открытым | `domain/needs.needs_state`: физическое распределение по полному количеству (открытый остаток), погашение — отдельный зачёт после прямой продажи | U `a_reserve_shipped_in_full_holds_nothing_on_either_basis` |
| 2 | Неверное ручное распределение сохраняется | `services/needs._check_allocation` — расчёт `domain.allocate` до записи → 422 | I `an_allocation_over_a_line_is_refused_before_it_is_saved` |
| 3 | Неполное распределение на одну строку снимает пометку | `domain/needs.allocate`: без условия `len(candidates) > 1` | U `a_manual_part_on_one_line_must_cover_the_shipment`; ожидание в `test_supply_planner_needs.py` |
| 4 | Нулевой остаток отгрузки — неоднозначная | `allocate`: `ship.quantity <= 0` — пропуск | U `a_shipment_of_nothing_is_never_ambiguous` |
| 5 | Исчерпанный резерв «похож» | `needs_state`: открытое количество > 0 | U `a_reserve_shipped_in_full_is_not_similar` |
| 6 | Недельный баланс при неизвестном остатке | `pipeline.compute`: `balance`/`lost` = None, правила Q-32 не задействуются; шаблон — «—» | U `no_stock_shows_no_weekly_balance_and_engages_no_shortfall_rule` |
| 7 | MOQ/кратность не названы без остатка и при phase_out | `pipeline.compute`: `no_moq`/`no_multiple` после всех ветвей | U `missing_moq_and_multiple_are_named_without_stock_or_when_phased_out` |
| 8 | Зацикливание `ceil_to` | точное число кратностей (`Fraction`), произведение с нужной точностью | U `rounding_to_a_tiny_multiple_of_a_huge_value_ends_exactly` |
| 9 | Старт истории отчёта — по окну | `demand.first_demand_day` (`erply_read.first_sale_date`) как старт при пустом `sales_start` | I `the_report_starts_the_history_at_the_first_sale_not_at_the_window` |
| 10 | Нет теста связанных продаж в отчёте | тест через `quality.cases` | I `the_report_leaves_out_sales_of_confirmed_needs` |
| 11 | Нулевой срок поставки → 1 | `quality.cases`: без `max(1, …)` | I `an_arrival_on_the_same_monday_is_a_lead_of_week_0` |
| 12 | Замок очереди после чтения контекста | `recalc.lock` до `context` в `run_all` | I `the_run_holds_the_queue_lock_while_it_reads_its_context` |
| 13 | `previous_result` вне savepoint | чтение внутри `_store_pair` | I `a_failed_read_of_the_previous_result_fails_only_its_pair` |
| 14 | Сбой завершения оставляет `running` | запись `done` и `close` — внутри `try` | I `a_failure_while_closing_the_run_gives_the_requests_back` |
| 15 | Склад формы распределения | `card.allocate_shipment`: принимается отгрузка, показанная на карточке (`ambiguous_shipments`); проверка — `needs.product_inputs` без склада отгрузки | I `a_shipment_from_another_warehouse_is_allocated_on_the_card_that_shows_it` |
| 16 | Немедленный результат перекрыт полным | `_current_ids`, `previous_result`: порядок по `PlanningRun.started_at` | I `an_immediate_result_made_during_a_full_run_stays_current` |
| 17 | Ставки и версии из двух чтений | `rates.domain_rates_of(active_rates)` | I `the_rates_and_their_versions_come_from_one_read` |
| 18 | Ручные правила до 0025 | `rules.status_of`: `origin = manual` → `manual` | I `a_rule_chosen_by_hand_before_the_manual_class_is_read_as_manual` |
| P2 | Токен расходуется при отказе | `card._change`: токен и изменение в одном savepoint | I `a_refused_form_can_be_corrected_and_sent_again` |
| P2 | Импорт: производители на каждую строку | `sku.owners_of` один раз | I `an_import_reads_the_owners_once` |
| P2 | Свежесть — второе соединение | `render(…, db=db)` во всех экранах модуля | I `a_screen_reads_the_freshness_in_its_own_session` |
| P2 | Старые коэффициенты «1.00» | сравнение с текущей версией по значению | I `coefficients_stored_as_1_00_equal_the_same_typed_as_1` |
