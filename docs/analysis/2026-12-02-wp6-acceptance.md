# WP6 — сценарии приёмки B и SP и их тесты

Сверка 02.12.2026 (срез 15). Ожидаемые значения тестов — ручные расчёты из `ACCEPTANCE_V1.md`, ТЗ и
docstring тестов. `unit/` — чистые функции `domain`, `integration/` — с базой и экранами.

| Сценарий | Статус | Тесты |
|---|---|---|
| B01 все каналы в одном спросе | V1, есть | `unit/test_sp_demand.py::test_b01_sp12…`, `integration/test_supply_planner_demand.py` |
| B02 заказ Base уже в Erply | адаптировано, есть | `integration/test_supply_planner_acceptance.py::test_b02…` (повтор синхронизации — те же входы и результат), E02 — WP4 |
| B03 перемещение не спрос | V1, есть | `unit/test_sp_demand.py::test_b03…` |
| B04 нулевой физический остаток | V1, есть | `unit/test_sp_projection.py::test_b04…` (E01 — WP4) |
| B05 разовая закупка сети | V1, есть | `unit/test_sp_demand.py::test_b05…`, `integration/test_supply_planner_demand.py` |
| B06 частичная поставка PO | V1*, есть (Q-05 — допущение) | `unit/test_sp_receipts.py::test_b06…`, `integration/test_supply_planner_supply.py::test_b06…` |
| B07 ETA сдвинута на 30 дней | адаптировано, есть | `integration/test_supply_planner_run.py::test_b07…` (ETA сдвинута, срок ближе) |
| B08 спрос вырос | V1, есть | `unit/test_sp_forecast.py::test_b08…` |
| B09 отсутствие скрывало спрос | V1, есть | `unit/test_sp_demand.py::test_b09…`, `unit/test_sp_forecast.py::test_h_counts…` |
| B10 MOQ и кратность | V1, есть | `unit/test_sp_recommendation.py::test_sp13_3_b10…` |
| B11 предложение изменено в заказе | V1 — WP7 (заказы) | — |
| B12 повторная команда создать PO | адаптировано — WP7 | — |
| B13 новый товар без истории | V1, есть | `unit/test_sp_forecast.py::test_b13…`, `unit/test_sp_plan.py::test_b13…`, `integration/test_supply_planner_plan.py` (аналог из истории) |
| B14 зависла выгрузка Erply | адаптировано — E04 (WP4) | — |
| SP01 корректировка и немедленный пересчёт | есть | `unit/test_sp_forecast.py::test_sp01…`, `integration/test_supply_planner_card.py::test_sp01…` |
| SP02 сезонность и рост | есть | `unit/test_sp_forecast.py::test_sp02…`, `::test_seasonality_from_history…` |
| SP03 закрытие завода сдвигает срок | есть | `unit/test_sp_calendar.py::test_a_closure…`, `unit/test_sp_cost.py::test_sp03…` |
| SP04 дефицит на 6-й, приход на 7-й | есть | `unit/test_sp_projection.py::test_sp04…` |
| SP05 остаток для планирования | есть | `unit/test_sp_demand.py::test_sp05…`, `integration/test_supply_planner_acceptance.py::test_sp05…` |
| SP06 воспроизводимость | есть | `integration/test_supply_planner_run.py::test_a_run…` (хеши входов и результата) |
| SP07 нехватка параметров | есть | `unit/test_sp_recommendation.py::test_sp07…`, `unit/test_sp_calendar.py::test_missing_stage…`, `integration/test_supply_planner_supply.py::test_the_earliest_arrival…` |
| SP08 (1)–(8) двойной учёт | есть | `unit/test_sp_needs.py`, `integration/test_supply_planner_needs.py` |
| SP09 допущения видны | есть | `integration/test_supply_planner_run.py::test_sp09…`, `integration/test_supply_planner_table.py` |
| SP10 ориентировочная стоимость | есть | `unit/test_sp_cost.py::test_sp10_sp14…`, `integration/test_supply_planner_table.py::test_financials…` |
| SP11 автоматический пересчёт | есть | `integration/test_supply_planner_run.py::test_sp11…` |
| SP12 все каналы | есть | см. B01 |
| SP13 (1)–(8) траектория и Q-32 | есть | `unit/test_sp_recommendation.py`, `unit/test_sp_projection.py` |
| SP14 перевозка на единицу | есть | `unit/test_sp_freight.py::test_sp14…`, `integration/test_supply_planner_rates.py` |
| SP15 метрики варианта | есть | `unit/test_sp_variant.py::test_sp15…` |
| Производительность | есть | `integration/test_supply_planner_acceptance.py::test_performance…`: 120 пар (60 товаров × 2 склада, 12 480 строк продаж) — 9,8 с 02.12.2026 на машине разработки |

SP13 (8) «неустранимый дефицит утверждение не блокирует; строка с правилом-допущением помечена» —
блокировка утверждения появляется с заказами (WP7); пометки проверены в SP09.
