# Узкая проверка 4 WP7 — запрос

Узкая проверка 3: `docs/reviews/2026-12-04-wp7-verify-3.md` (Sol, high; NEEDS OWNER DECISION). Решение
владельца 04.12.2026 (D-67): исправить и проверить на Sol **только дифф этих исправлений** (база —
`7b935e2`) по пунктам этой таблицы; новые находки — лишь внесённые самими исправлениями. Описание —
`DECISIONS.md`, D-71, пункт «Исправления по узкой проверке 3 WP7». U — `tests/unit/`, I —
`tests/integration/`.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| Н3 | `(-have) % step` для Decimal отрицателен | `top_up`: `rest = have % step`, первый шаг `step - rest` (или `step`) | U `test_sp_composition.py::test_topping_up_cases_of_the_narrow_verify_3` (полный контейнер 1 + 9 м³ — ничего), `::test_topping_up_keeps_its_invariants_on_random_layouts` (600 случаев) |
| Р1 | Добор берёт «не помещается в контейнер» | `top_up.fits`: и `overflow`, и `too_big` | U `::test_topping_up_cases…` (единица 11 м³ — не берётся), свойственный тест |
| Р2 | Без числа контейнеров добор открывает контейнеры | `top_up`: `count is None` — ничего | U `::test_topping_up_cases…` |
| 13 | `cost()` строит раскладку снова, если переданная None | `order_cost.cost`: отличает «не передано» (`_UNSET`) от «раскладки нет» (None) | I `test_supply_planner_order_review.py::test_no_layout_given_is_no_layout_not_a_second_reading` |
| 3 | Тест истории пропустит показ текущей ETA во всех версиях | Два переноса одного контейнера: новейшая версия — 10 июня, предыдущая — 3 июня, порядок в истории | I `test_the_card_shows_each_container_freight_and_eta_history` |
| 6 | Нет теста «до замка пусто → под замком пусто → донор появился» | Тест: «нет черновика следующего окна», ни одной новой версии | I `test_supply_planner_variants.py::test_a_next_draft_appearing_after_the_check_under_the_lock_is_not_used` |

Мутационная проверка: возврат `(-have) % step` и проверки только `overflow` — оба модульных теста
падают.
