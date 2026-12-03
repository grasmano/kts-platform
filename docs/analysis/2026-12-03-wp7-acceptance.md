# WP7 — сценарии приёмки O и их тесты

Сверка 03.12.2026 (после среза 8). Ожидаемые значения тестов — ручные расчёты из `ACCEPTANCE_V1.md` и
docstring тестов. `unit/` — чистые функции `domain`, `integration/` — с базой и экранами. Устройство —
`DECISIONS.md`, D-71.

| Сценарий | Статус | Тесты |
|---|---|---|
| O01 группировка | есть | `integration/test_supply_planner_drafts.py::test_recommendations_are_grouped…` |
| O02 MOQ и кратность, округление видно | есть | `integration/test_supply_planner_drafts.py::test_a_line_shows_the_recommendation…` (округление — расчёт WP6: `unit/test_sp_recommendation.py`) |
| O03 компоновка, объём и масса, заполнение, переполнение явно | есть | `unit/test_sp_composition.py` (T21, T22, переполнение, предел 500), `integration/test_supply_planner_order_review.py::test_the_approved_layout_is_frozen`, `integration/test_supply_planner_composition.py` (ещё контейнер, перенос в следующее окно) |
| O04 Edit / Add / Remove / Approve, причина, журнал | есть | `integration/test_supply_planner_order_screens.py::test_o04…` (правка, удаление, добавление), `integration/test_supply_planner_orders.py` (версии, журнал), `integration/test_supply_planner_approval.py` |
| O05 неизменность утверждённого, отклонение — предложение | есть | `integration/test_supply_planner_drafts.py::test_an_existing_order_is_never_overwritten…`, `integration/test_supply_planner_orders.py::test_every_action…`, `unit/test_sp_orders.py` |
| O06 статусы и ETA с историей и пересчётом | есть | `unit/test_sp_orders.py` (переходы), `integration/test_supply_planner_order_review.py::test_a_container_has_its_own_eta` (T20), `integration/test_supply_planner_orders.py::test_the_eta_keeps_its_history`, `integration/test_supply_planner_order_screens.py::test_o06…` (T19, T20) |
| O07 нет повторной рекомендации, после PO — только PO | есть | `integration/test_supply_planner_order_receipts.py` (T16), `integration/test_supply_planner_order_screens.py::test_o07…` |
| O08 выгрузка XLSX | есть (формат — допущение до Q-20) | `integration/test_supply_planner_order_export.py` |
| O09 права утверждения, 403 и журнал | есть | `integration/test_supply_planner_order_screens.py::test_o09…` |
| O10 блокировка утверждения по строкам | есть | `unit/test_sp_approval.py`, `integration/test_supply_planner_approval.py`, `integration/test_supply_planner_order_screens.py::test_o10…` |
| O11 стоимость перевозки заказа | есть (Q-35 — допущение) | `unit/test_sp_order_freight.py`, `integration/test_supply_planner_order_cost.py` |
| O12 сравнение вариантов | есть (Q-36 — допущение) | `unit/test_sp_composition.py::test_free_room…`, `unit/test_sp_variant.py::test_totals…`, `integration/test_supply_planner_variants.py` (T23, T24) |
| B11 предложение изменено в заказе (из WP6) | V1, есть | O05: отклонение показано, применяется явным действием — `test_an_existing_order_is_never_overwritten…`, `test_o04…` |
| B12 повторная команда создать PO (из WP6) | адаптировано, есть | повторная выгрузка — тот же номер (`test_o08…`); строка PO связывается с одной строкой заказа, двойного прихода нет (`test_o07…`, T16) |

Допущения WP7 (класс D-61, D-71): Q-20 — формат и номер выгрузки; Q-27 — упаковка одной единицы;
Q-35 — перевозка по объёму; Q-36 — ставка хранения; доля перевозки — «в стоимости с перевозкой».
