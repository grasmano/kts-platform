# Проверочное ревью: WP6, порция 1 (расчётное ядро) — запрос

Основное ревью: `docs/reviews/2026-12-02-wp6-core.md` (Astra, high; 21 [P1], 1 [P2]). По D-67
проверочный цикл смотрит **только дифф исправлений** (база — `1828dc2`, коммит перед ними) и
только перечисленные ниже находки; новые находки — лишь внесённые самим исправлением. Тесты
находок — `tests/unit/test_sp_review_core.py`; технические решения — D-70, раздел «Исправления по
ревью ядра WP6 на Astra».

| # | Находка | Исправление |
|---|---|---|
| 1 | Одна отгрузка гасит две потребности (прямая связь продажи + резерв) | `needs.needs_state`: прямая связь сначала расходует строку отгрузки, на резерв идёт остаток; тест `test_one_shipment_never_extinguishes_two_needs` |
| 2 | Разовая часть больше количества связи | бюджет по связи в порядке отгрузок; `test_the_one_off_part_is_capped_by_the_link` |
| 3 | Ручное распределение: сумма на строку и полнота | `needs.allocate`: суммы по строке, ёмкость, неполное оставляет пометку; `test_a_manual_allocation_…` |
| 4 | Допуск сходства резерва из настроек | настройка `supply_planner.similar_reserve_pct` (по умолчанию 20 %), обе границы; `test_similar_reserve_within_the_tolerance_both_ways` |
| 5 | Непогашенная отложенная потребность прошлых недель теряется | `pipeline.compute`: перенос в неделю 0 при «отложенный»; `test_an_overdue_deferred_need_…` |
| 6 | Заказ из фиктивного нулевого остатка | `pipeline.compute`: без остатка — без заказа, риска и дефицита; `test_no_stock_read_…` |
| 7 | Период неустранимого дефицита | `projection.unavoidable`: недели с нехваткой этой недели; `test_the_largest_shortage_…` |
| 8 | Максимальная нехватка включала прошлые потери | `Balance.shortage`, `risk`; тот же тест |
| 9 | Ручной `w` при отсутствии плана | `forecast.forecast`: «нет плана» раньше ручного `w`; `test_no_plan_keeps_w_1_…` |
| 10 | Правило валюты цены Erply не помечалось | `pipeline.compute`; `test_an_erply_price_marks_its_currency_rule` |
| 11 | Правила Q-32 помечались всегда | по фактической нехватке и конкуренции; `test_rules_are_marked_only_when_engaged`; изменено ожидание в `tests/integration/test_supply_planner_run.py` |
| 12 | Нет упаковки — не в неполноте | `no_package` при любом количестве; тот же тест |
| 13 | MOQ/кратность не проверялись при «заказ не нужен» | `recommendation.recommend`; `test_missing_moq_is_named_even_without_an_order` |
| 14 | Срок поставки обрезался до 26 недель | `quality.case`: полный срок, без фактов — вне метрики; `test_the_lead_time_is_not_cut_to_26_weeks` |
| 15 | `N` недель — не от старта истории | `quality.case`; `test_n_weeks_count_from_the_start_of_the_history` |
| 16 | Связанные продажи в проверке качества | `services/quality.cases` передаёт разовые количества связей |
| 17 | Срок в отчёте — другое правило недели | `services/quality.cases` — `cost.arrival_week` |
| 18 | «ETA прошла» по неделе, а не по дате | `receipts.place(…, as_of)`; `test_an_eta_passed_earlier_in_the_same_week` |
| 19 | Отрицательная неделя от остатка округления | `plan._with_remainder`: вниз, остаток — на последнюю неделю с долей; `test_rounding_never_makes_a_week_negative…` |
| 20 | Округление вверх могло дать меньше | `recommendation.ceil_to` с проверкой результата; `test_rounding_up_is_up_whatever_the_precision` |
| 21 | Тест дробного роста повторял код | независимый расчёт через `math`; `test_fractional_growth_against_an_independent_calculation` |
| P2 | Разная запись равных `Decimal` в хеше | `pipeline._plain`; `test_equal_quantities_have_one_canonical_text` |
