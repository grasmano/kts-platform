# Узкая проверка исправлений по проверочному ревью WP7 — запрос

Проверочное ревью: `docs/reviews/2026-12-03-wp7-verify.md` (Sol, high; CHANGES REQUESTED: 9 закрыты,
10 частично, 3 новые [P1]). Решение владельца 03.12.2026 (D-67): исправить и проверить на Sol
**только дифф этих исправлений** (база — `ab6cd71`) по находкам этой таблицы; новые находки — лишь
внесённые самими исправлениями. Описание — `DECISIONS.md`, D-71, пункт «Исправления по проверочному
ревью WP7». U — `tests/unit/`, I — `tests/integration/`.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| Н1 | Экраны теряют замороженные контейнеры: статус, ETA, PO, повторное открытие отклоняются | `web/orders.py`: состояние — `replace(order.state, …)`; «открыть заново» — `boxes=()`; `domain.orders.check_change`: снятие контейнеров при повторном открытии и их появление при утверждении не считаются сменой ETA контейнеров | I `test_supply_planner_order_review.py::test_an_order_approved_through_the_form_lives_on_through_the_forms` (утверждение → ETA → ETA контейнера → открыть заново → утверждение → заказан → PO → отгружен → получен при снятом типе — всё через формы) |
| Н2 | Заморозка не той раскладки, что прошла проверку | `services/approval.prepare` — одна раскладка для `readiness` и `_approved` | I `test_supply_planner_order_review.py::test_the_layout_frozen_is_the_one_judged_ready` (упаковка меняется между проверкой и заморозкой — заморожено 120, поступление 120) |
| Н3 | Время «добрать» зависит от числа единиц | `domain.composition.top_up`: деление пополам по кратностям, второй проход для возвращённого | U `test_sp_composition.py::test_topping_up_takes_few_layouts_whatever_the_quantity` (миллион единиц — меньше 100 компоновок), `::test_topping_up_never_pushes…` |
| 3 | История без ETA контейнеров | `orders.container_etas`; история карточки — ETA каждого контейнера по версиям | I сквозной тест выше (версия `container_eta`) |
| 4 | Тест снятого типа без заморозки; миграция без заполнения | Сквозной тест получает заказ, утверждённый с заморозкой, при снятом типе; заполнение 0028 не нужно — заказов до неё нет (D-71) | I сквозной тест |
| 6 | Повторный поиск второго черновика под замком | Второй черновик — найденный до замка, перечитан по id; иначе «устарело» (`variants.apply`, `composition.move_overflow`) | I `test_supply_planner_variants.py::test_topping_up_waits…`, `test_supply_planner_composition.py::test_moving_the_overflow_waits_for_an_edit_of_the_next_draft` |
| 8 | Нет значений MOQ и кратности | `order_origin.LineOrigin.moq_value`, `multiple_value`; строка карточки | I `test_supply_planner_order_review.py::test_a_route_with_a_stage_without_days_is_no_data` (100 и 24) |
| 11 | Тест не различает текущее и рекомендованное | Тест: текущее 96, рекомендовано 72; «отложить» — 96; «добрать» — сумма по черновикам сохраняется | I `test_supply_planner_variants.py::test_variants_keep_the_draft_quantities_and_top_up_moves_exactly_what_it_takes` |
| 13 | На единицу — и на переполнение; неполнота скрыта; «N × ставка» | `variants.build`: на размещённые единицы; экран сравнения — `cost.incomplete`; карточка — `freight.per_container` | U `test_sp_order_freight.py` (O11); I `test_supply_planner_order_review.py::test_what_overflows_pays_no_freight` |
| 16 | Класс ставки хранения из реестра правил | `variants.build`: `holding_row.origin` | I `test_supply_planner_variants.py::test_the_comparison_screen…` («Хранение, EUR (ручная настройка)») |
| 17 | Срок маршрута без этапа — класс маршрута | `order_origin`: этап без дней — «нет данных» | I `test_a_route_with_a_stage_without_days_is_no_data` |
| 18 | Отметка не привязана к тексту ограничений | Форма передаёт `constraints_seen`; `approval.readiness` сравнивает с текущим текстом | I `test_supply_planner_approval.py::test_container_constraints_must_be_confirmed_as_checked` (старый текст — отказ) |
| 19 | Журнал Add не проверен | Тест проверяет запись `supply_planner.order_saved` с автором, действием, числом строк и причиной | I `test_supply_planner_order_screens.py::test_o04_add_a_line_by_its_code` |
