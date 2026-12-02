# Проверочное ревью WP6: обе порции одним циклом — запрос

Решение владельца 02.12.2026: один проверочный цикл на Astra вместо двух. Дифф от `1828dc2`
содержит исправления обеих порций: `6b8e035` (порция 1, ядро) и `8709563` (порция 2, данные);
коммиты `1828dc2..eaf0dc4` между ними — только документы ревью. По D-67 смотреть **только эти
исправления** и только находки двух таблиц ниже; новые находки — лишь внесённые самими
исправлениями. Вердикт — по каждой находке обеих порций.

## Проверочное ревью: WP6, порция 1 (расчётное ядро) — запрос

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

## Проверочное ревью: WP6, порция 2 (данные, прогон, экраны) — запрос

Основное ревью: `docs/reviews/2026-12-02-wp6-data.md` (Astra, high; 32 [P1], 2 [P2]). По D-67
проверочный цикл смотрит **только дифф исправлений** (база — `eaf0dc4`, коммит перед ними) и
только перечисленные ниже находки; новые находки — лишь внесённые самим исправлением. Тесты
находок — `tests/integration/test_supply_planner_review_data.py` (ниже — имя теста без префикса
`test_`) и `tests/integration/test_erply_sample_check.py`; технические решения — D-70, раздел
«Исправления по ревью данных WP6 на Astra»; миграция `0025_supply_planner_review_fixes.py`.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | CLI `sp-forecast-quality` без регистрации модуля | `app/cli.py`: `supply_planner.register()` | `the_quality_command_runs_in_its_own_process` (дочерний процесс) |
| 2 | Склад без Erply без ручного остатка | `ManualStock`/`ManualStockVersion`, `supply.save_stock`, форма `/stock` карточки, `run._stock` | `a_warehouse_without_erply_plans_from_its_counted_stock` |
| 3 | Дробное `Q` срывает запись | колонка — `quantize(1e-6, ROUND_CEILING)`, точное — в `result` | `a_fractional_recommendation_is_stored_not_failed` |
| 4 | Ошибка пары вне `try` / испорченная транзакция | `_store_pair`: всё в `begin_nested()`; сбой прогона — `failed` + `recalc.release` | `a_database_error_of_one_pair_never_stops_the_run` |
| 5 | Истёкший/отменённый резерв гасит потребность | `DocumentLineRow.reserves_on(as_of)` (правило E12), `needs.inputs(…, as_of)` | `a_dead_reserve_does_not_extinguish_the_need[expired, cancelled]` |
| 6 | Общая отгрузка двух складов не гасит ни одну потребность | `needs.inputs`: потребности и связи товара всех складов Erply; `pipeline.compute` берёт только свои | `a_shipment_based_on_two_warehouses_is_allocated_once` |
| 7 | Одна приёмка вычитается из заказов двух складов | `supply.incoming`: распределение по заказам всех складов, затем строки склада | `one_receipt_is_spread_over_the_orders_of_both_warehouses` |
| 8 | Нет ручного распределения неоднозначной отгрузки | маршрут `/allocations` (`edit`, только отгрузка своей пары), список отгрузок `needs.ambiguous_shipments` | `the_planner_allocates_an_ambiguous_shipment_on_the_card` |
| 9 | Нельзя изменить подтверждённую потребность | маршрут `/needs/edit` (версия той же потребности, снятие — `active`) | `a_confirmed_need_is_corrected_not_doubled` |
| 10 | Повторная отправка формы создаёт вторую запись | токен формы `services/submission.py`, таблица `form_submission`, `_change` | `the_same_card_form_sent_twice_changes_once` |
| 11 | Изменение во время прогона теряется | `recalc.take/close/release`, `RecalcRequest.run_id`; `request` не присоединяется к взятому | `a_change_during_the_run_asks_for_a_new_run` |
| 12 | Справочники WP5 не ставят пересчёт | `reference.save_manufacturer/save_container_type` → `recalc.request(all)` | `a_container_or_manufacturer_change_asks_for_a_recalculation` |
| 13 | Сравнение с немедленным прогоном другой пары | `run.previous_result` — последний результат той же пары | `the_comparison_skips_an_immediate_run_of_another_pair` |
| 14 | Немедленный результат скрыт до полного прогона | `run._current_ids`: без полного — немедленные | `an_immediate_result_is_shown_before_the_first_full_run` |
| 15 | Свежесть остатков общая для всех складов | `Context.stale_stock/stale_for`, `erply_read.warehouse_stock_times` | `stale_stock_of_one_warehouse_marks_only_its_results` |
| 16 | Хеш не того объекта; продажи 30/90/365 вне снимка | `result_hash = digest(plain_result)`; `inputs.sales_days`, правила в `inputs.sources.rules` | `the_result_hash_covers_what_is_stored_and_the_snapshot_its_sources` |
| 17 | Нет происхождения и версий параметров | `inputs.sources` (версии и классы, откуда MOQ/кратность, остаток); в карточке — «Откуда параметры» | тот же тест (MOQ завода → MOQ товара) |
| 18 | Ручной выбор правила = допущение | статус `manual`, `rules.manual_choices`, `result.manual_rules`; значок в реестре | `a_rule_chosen_by_hand_is_a_manual_setting_not_an_assumption`; ожидание в `test_supply_planner_table.py` изменено на `manual` |
| 19 | Гонка цены и параметров SKU | `sku._lock_sku` (`INSERT … ON CONFLICT` + `FOR UPDATE`) до чтения версии; `merge` под замком | `a_parallel_price_and_moq_keep_both` (два соединения) |
| 20 | Завод чужого производителя | `sku._check` и `import_bindings`: `manufacturers_of` | `a_product_takes_only_a_factory_of_its_manufacturer` |
| 21 | История аналога со связанными продажами | `web/plans.analog`: `needs.one_off` | `the_analog_history_leaves_out_sales_of_confirmed_needs` |
| 22 | E06: неизвестное время изменения = «после синхронизации» | `sample_check._check_orders`: только при обоих временах; счётчик `order_change_time_unknown` | `test_erply_sample_check.py::test_an_order_row_without_a_time_of_change_stays_a_difference` |
| 23 | E06: нет сохранённого нуля — не в счётчиках | обход всех известных товаров склада; `stock_zero_missing_here` | `test_erply_sample_check.py::test_a_zero_missing_in_the_database_is_a_difference` |
| 24 | Права финансовых маршрутов после разбора формы | `web/reference.form_of` — форма зависимостью после `FinancialAdmin` (ставки, цена) | `a_malformed_body_is_refused_as_forbidden_without_the_permission` |
| 25 | Лишние поля multipart в импортах XLSX | `web/reference.only_fields` на импорт планов и привязок | `an_upload_with_a_field_the_route_does_not_take_is_refused` |
| 26 | Точность чисел форм | шаблоны по колонкам: `FreightAmount`, `Percent`, `EurRate`, `Volume`, `Mass`, `Coefficient`, `Growth`, `Weight` | `numbers_with_more_places_than_their_column_are_refused` |
| 27 | Таблица без серверной пагинации | `run.table_page` (фильтр, сортировка, `OFFSET/LIMIT ≤ 500`, только колонки таблицы); `run.current_result` для карточки | `the_table_is_paged_on_the_server` |
| 28 | Свежесть не на всех экранах | `web/reference.render` добавляет свежесть; макрос `data_state` во всех шаблонах модуля; время расчёта в карточке | `the_card_shows_freshness_week_components_and_cost_with_freight` |
| 29 | Нет `P/S/G` по неделям | `pipeline.WeekRow`: `plan`, `seasonality`, `growth`, `base`; колонки карточки | тот же тест |
| 30 | Нет стоимости с перевозкой в карточке | `sp_card.html` (`financials`) | тот же тест |
| 31 | Две ставки хранения при первом вводе | индекс `uq_holding_rate_one`, `INSERT … ON CONFLICT` | `the_holding_rate_stays_one_row` |
| 32 | Отчёт качества: мало истории | `quality.cases`: от ранней даты отсчёта на `max(N, 156)` недель | `the_quality_report_reads_history_for_n_of_156` |
| P2 | Лимит недель импорта — 500 | `plan.import_rows`: проверка объединённых планов до записи | `an_import_past_the_week_limit_is_refused_before_anything_is_saved` |
| P2 | Сезонность `1` и `1.00` — разные версии | `sku._canonical` | `the_same_seasonality_typed_differently_adds_no_version` |

Изменённые ожидания старых тестов: `test_supply_planner_card.py` — формы карточки несут токен
`submission`; `test_supply_planner_table.py` — ручной выбор правила имеет статус `manual`;
`test_supply_planner_needs.py` — `needs.state` получает дату расчёта. Алгоритм прогона —
`wp6-2` (в неделях результата появились составляющие прогноза).
