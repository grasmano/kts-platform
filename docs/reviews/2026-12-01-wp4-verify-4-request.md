# Фокус проверочного ревью WP4, цикл 4

Проверяются находки цикла 3 `docs/reviews/2026-12-01-wp4-verify-3.md`: 9 [P1]. Пункты, признанные
там RESOLVED, не перепроверять. Решение — D-66, «Цикл 4». База — `4230155`; исправления цикла 3 —
`9500d4e`, цикла 4 — следующим коммитом. Модель — `gpt-6.2-sol`, high. Тесты —
`tests/integration/test_erply_review_fixes_4.py`.

| Находка цикла 3 | Исправление | Тест |
|---|---|---|
| Гонка — не через реальный старт | Поток вызывает настоящий `engine._start()`, который останавливается внутри, уже держа блокировку; форма в другом потоке ждёт её — проверено по `pg_locks` (одна неполученная advisory-блокировка); после старта форма получает E3014 | `test_a_real_run_start_holds_the_form_back_and_the_form_is_refused` |
| `rows` отменённого документа привязывают аккаунт | Счётчики записи копятся отдельно и попадают в счётчики прогона только после успешного savepoint записи (`handle`) | `test_rows_of_a_rolled_back_document_bind_no_account` |
| Привязка теряется после 500 пустых прогонов | `bound_account` ищет прогон со счётчиками записи одним SQL-запросом без ограничения выборки | `test_the_binding_run_is_found_behind_any_number_of_empty_attempts` |
| Метки старого аккаунта при новом | `dataset_freshness.account` (миграция `0012`): при старте прогона другого аккаунта метки (`erply_since`, `last_full_at`, `last_success_at`) сбрасываются; расписание при чужих метках планирует полную загрузку | `test_a_new_account_starts_with_a_full_load_not_the_old_marks` |
| Удаление по ответу с нечитаемым ID | Если в ответе перечитывания есть запись с нечитаемым ID, отсутствие документов этой пачки не выводится | `test_an_unreadable_id_in_a_reread_removes_nothing` |
| `recordsInResponse` | `complete_records` сверяет и `recordsTotal`, и `recordsInResponse` | `test_a_stated_number_in_response_must_match` |
| Повтор полной страницы с повреждённым ID | `pages()` останавливается, если страница целиком повторяет предыдущую (отпечаток содержимого), независимо от ID | `test_a_repeated_full_page_with_a_damaged_id_ends_the_paging` |
| PII в `record_key` | `record_label`: в журнал ошибок — только число, иначе метка `unreadable` (для всех наборов) | `test_a_damaged_id_is_journalled_without_its_content`, `test_record_labels_keep_numbers_only` |
| Полнота склада на одном снимке | Число товаров — подзапросом в том же операторе, что и число строк остатков | `test_stock_rows_counted_against_products_in_one_statement` и сценарии цикла 3 |

## Прогоны
`tools/check.ps1` — итог в журнале ревью.
