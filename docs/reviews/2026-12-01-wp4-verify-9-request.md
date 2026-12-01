# Фокус проверочного ревью WP4, цикл 9

Проверяются находки цикла 8 `docs/reviews/2026-12-01-wp4-verify-8.md`: 7 [P1]. Решение владельца
01.12.2026 — вариант А: исправить все и провести ревью снова. Решение — D-66, «Цикл 9». База —
`4230155`; цикл 8 — `9d69116`, цикл 9 — следующим коммитом. Модель — `gpt-6.2-sol`, high. Тесты —
`tests/integration/test_erply_review_fixes_8.py`, если не указано другое.

| Находка цикла 8 | Исправление | Тест |
|---|---|---|
| 1. Разный разбор ID при подсчёте и записи | `_dedup_key` читает ID так же, как `allowlist.integer` (`int(str(value))`: `" 3 "` — 3), только положительные, не bool | `test_an_id_with_spaces_is_the_same_id_for_counting_and_writing` |
| 2. Выводы завершённых шагов, отброшенные при сбое | Каждый вывод отмечает в курсоре свою единицу продвижения (`RunState.units`: `flag:done:<шаг>`, `window:<ключ>:<i>`, `list:purchases:types:<тип>`, `flag:<ключ>:done`); продолжение упавшего прогона (`engine._rewind`) снимает эти отметки — шаги, окна и типы, чьи выводы отброшены, читаются заново, и успех прогона без их выводов невозможен. Журнал удалений читается в каждом прогоне и единиц не имеет | `test_a_step_whose_conclusion_was_dropped_is_read_again` (склад), `test_a_document_type_whose_conclusion_was_dropped_is_read_again` (тип закупок) |
| 3. Старые ID в перечитываемом справочнике | `_paged_reference` и товары собирают присутствующие ID только из текущего чтения шага (из курсора — ничего); у товаров нет промежуточных отметок проходов | `test_a_reference_read_again_does_not_count_ids_of_the_failed_reading` |
| 4. `open:seen` при повторе шага | Шаг открытых заказов при каждом чтении начинает `open:seen` заново | `test_an_open_order_closed_before_the_step_is_read_again_is_reread_by_id` |
| 5. Начало журнала сверки | `reconcile:from` сохраняется вместе с окном сверки; журнал начинается с него и при продолжении | `test_the_log_of_a_resumed_reconciliation_starts_at_its_window` |
| 6. Противоречивый ответ при перечитывании по ID | Записи сохраняются (ошибочные журналируются), затем ответ проверяется `complete_records` — E3013, шаг не отмечается выполненным | `test_a_contradicting_reread_fails_after_journalling_its_bad_record`; `test_erply_review_fixes_3.py`, `_4.py` |
| 7. Сужение ID в отложенных изменениях | Сравнение `cast(ids[0] ->> 0, BIGINT)` | `test_a_document_with_a_large_id_read_twice_in_a_run` |

Изменены ожидания тестов продолжения (`test_erply_sync_catalog.py`, `test_erply_review_fixes_5.py`):
шаги и окна, сделавшие выводы, при продолжении читаются заново.

## Прогоны
`tools/check.ps1` — итог в журнале ревью.
