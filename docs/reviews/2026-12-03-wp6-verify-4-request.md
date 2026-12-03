# Узкая проверка исправления новой [P1] узкой проверки WP6 — запрос

Узкая проверка: `docs/reviews/2026-12-03-wp6-verify-3.md` (Astra, high; NEEDS OWNER DECISION: все 7
находок закрыты, новая [P1] и [P2] к тесту). Решение владельца 03.12.2026 (D-67, вариант 1):
исправить адресно и проверить на Astra **только дифф этого исправления** (база — `81efffc`, коммит
перед ним) и только находки этой таблицы; новые находки — лишь внесённые самим исправлением.
Описание — `DECISIONS.md`, D-70, «Исправления по короткой проверке WP6», пункт «Узкая проверка».
Тесты: `tests/unit/test_sp_needs.py`, `tests/unit/test_sp_review_core.py`,
`tests/unit/test_sp_review_verify.py` (U) и `tests/integration/test_supply_planner_review_verify.py`
(I), разделы «the narrow check of the verify fixes» и «the narrow check of the verify-2 fixes».
Ожидания тестов — ручные расчёты в их описаниях.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| P1 | Сохранённое ручное распределение после синхронизации неисполнимо (более ранняя отгрузка 120 выбрала оба резерва 60 + 60, ручная часть 10 — на один из них): расчёт пары — `calc_error`, форма в карточке не показывается, исправить нельзя | `domain/needs.allocate(…, strict)`: `True` — отказ на любую неисполнимую часть; набор — строго только для этих отгрузок; без строгости (`needs_state`, расчёт) неисполнимая сохранённая часть не применяется — черновое распределение отгрузки, отгрузка в `conflicts`, строки резерва её документов-оснований и названные в ней — в `conflict_lines`; `LinkState.conflict`, `NeedState.conflict`, `Result.conflicts`; `pipeline.compute` — флаг пары `allocation_conflict` (i18n ru/en, красная метка, фильтр таблицы) | U `an_unlinked_line_takes_a_shipment_first_and_a_wrong_manual_allocation_is_refused`, `a_manual_allocation_is_checked_per_line_and_for_completeness`, `a_manual_part_on_a_reserve_shipped_in_full_is_refused`; I `an_allocation_made_impossible_by_the_synchronisation_is_marked_and_removed_on_the_card` (полный путь: распределение через форму → более ранняя отгрузка из синхронизации → прогон без `calc_error` с флагом → форма и кнопка в карточке → повтор неверной части 422 → снятие → флаг снят) |
| P1 | (то же) исправление из карточки | `web/card.py`: форма распределения и при `allocation_conflict`; `ambiguous_shipments` включает отгрузки с конфликтом, их сохранённое распределение и признак конфликта; `POST …/allocations/off` — «Снять распределение» (`needs.allocate(…, [], active=False)`, только для отгрузки, которую карточка показывает, без проверки строк), пересчёт пары сразу | I `…_marked_and_removed_on_the_card`; I `an_allocation_made_impossible_by_the_synchronisation_is_corrected_on_the_card` (исправление на открытый резерв B — флаг снят) |
| P1 | (то же) новый ввод неверной части — по-прежнему 422 | `services/needs._check_allocation`: строго только для сохраняемой отгрузки (`strict={ref}`) — чужой существующий конфликт не мешает исправлению; отказ и тогда, когда новое распределение делает неисполнимым другое сохранённое (новый конфликт: конфликты «после» минус «до») | U `a_conflict_elsewhere_never_stops_checking_another_shipment`; I `an_allocation_that_would_make_another_impossible_is_refused`; I `…_marked_and_removed_on_the_card` (повтор 10 на исчерпанный A — 422) |
| P1 | (то же) версия результатов | `pipeline.ALGORITHM = "wp6-4"` | U `the_algorithm_version_names_the_changed_results` |
| P2 | Интеграционный тест №1 проверял частично занятый резерв | Тест через форму карточки: единственный резерв 60, отгрузка 30/1 = 60 на него сохранена, отгрузка 31/1 = 10 на него — 422, версий по-прежнему одна | I `a_part_on_a_reserve_shipped_in_full_is_refused_before_saving` |

Допущения (записаны в D-70): снятие распределения одной отгрузки не отклоняется, даже если делает
неисполнимым распределение более поздней — та тогда помечается конфликтом; конфликт, в
документах-основаниях которого нет связанных строк, пометки не даёт (как неоднозначность).
