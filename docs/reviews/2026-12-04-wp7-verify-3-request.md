# Узкая проверка 3 WP7 — запрос

Узкая проверка 2: `docs/reviews/2026-12-03-wp7-verify-2.md` (Sol, high; NEEDS OWNER DECISION). Решение
владельца 04.12.2026 (D-67): исправить и проверить на Sol **только дифф этих исправлений** (база —
`a2c8d79`) по пунктам этой таблицы; новые находки — лишь внесённые самими исправлениями. Описание —
`DECISIONS.md`, D-71, пункт «Исправления по узкой проверке 2 WP7». U — `tests/unit/`, I —
`tests/integration/`.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| Н2 | Проверка упаковки читает справочник отдельно от раскладки | `approval.readiness`: `has_package` — по `prepared.items` (та раскладка, что замораживается) | I `test_supply_planner_order_review.py::test_the_package_is_judged_on_the_layout_that_is_frozen` |
| Н3 | «Добрать» теряет количество при некратных количествах | `domain.composition.top_up`: строки следующего окна по срочности; для каждой — сетка количеств «первый шаг дополняет остаток строки черновика, далее по кратности, либо вся строка», наибольшее без переполнения — делением пополам (`_grid`) | U `test_sp_composition.py::test_topping_up_makes_a_line_of_odd_quantity_whole` (пример ревью: 3, итог 4 и 2), `::test_topping_up_takes_few_layouts…`, `::test_topping_up_never_pushes…` |
| 13 | Перевозка на единицу по двум чтениям раскладки; тесты не проверяли | `order_cost.cost(…, laid)` — раскладка передаётся; `variants.build` — одна раскладка для суммы, единиц и пометки | I `test_supply_planner_variants.py::test_a_variant_with_overflow_shares_freight_over_what_is_laid` (25 за единицу, пометка на экране), `test_supply_planner_order_review.py::test_the_card_shows_each_container_freight_and_eta_history` («7000 EUR (3000 + 4000)») |
| 3 | Тест не проверяет дату ETA контейнера в истории | Тест проверяет текст истории карточки | I `test_the_card_shows_each_container_freight_and_eta_history` («2 — 2027-06-10») |
| 6 | При отсутствии второго черновика до замка `build` ищет его снова | `variants.build(…, search_next=False)` из `apply`: черновик, появившийся во время ожидания, — «устарело» | I `test_supply_planner_variants.py::test_a_next_draft_that_appears_while_waiting_makes_top_up_stale` |
