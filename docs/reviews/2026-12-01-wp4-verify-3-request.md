# Фокус проверочного ревью WP4, цикл 3

Проверяются находки цикла 2 `docs/reviews/2026-12-01-wp4-verify-2.md`: 12 [P1]. Пункты, признанные
там RESOLVED, не перепроверять. Решение — D-66, «Цикл 3». База — `4230155`; исправления цикла 2 —
`6cbcd50`, цикла 3 — следующим коммитом. Модель — `gpt-6.2-sol`, high. Тесты —
`tests/integration/test_erply_review_fixes_3.py`; слабые тесты цикла 2 по этим пунктам удалены из
`test_erply_review_fixes_2.py` и заменены.

| Находка цикла 2 | Исправление | Тест |
|---|---|---|
| Тест подмены версии реквизитов слишком слабый | Подмена активной версии сразу после первого чтения worker (однократная подмена `credentials.active`) | `test_a_version_activated_right_after_the_workers_read_is_not_used` |
| Нет теста гонки смены аккаунта и старта | Две транзакции в двух потоках: «старт прогона» держит блокировку и пишет `running` для A, форма сохраняет B и ждёт; после фиксации старта форма получает E3014, рабочим остаётся A | `test_a_change_of_account_waits_for_a_run_that_starts_and_is_then_refused` |
| Счётчики попытки привязывают аккаунт | `bound_account` — только прогон, который идёт, или со счётчиками записанных данных (`records`, `rows`, `documents`, `changed`, `checked` > 0) | `test_counters_of_attempts_bind_no_account` |
| Курсор другого аккаунта при продолжении | Продолжается только прогон того же аккаунта | `test_a_run_of_another_account_is_never_resumed` |
| Тест незакрытых документов не проверял запись | Заглушка отдаёт резерв 2023 года только на `getUnfulfilledDocuments=1`; строки есть в БД и не помечены удалёнными | `test_an_old_open_reservation_outside_every_window_is_stored` |
| PO удалены по неполному ответу | Перечитывание по `ids` (PO и резервы) выводит удаление только из полного ответа: `engine.complete_records` (та же проверка, что у остатков) | `test_an_incomplete_answer_by_id_removes_nothing` |
| Неверный ID ломает дедупликацию страницы | `pages()` использует как ключ только целое или строку; запись с другим ID уходит в свой обработчик | `test_a_record_with_an_unusable_id_goes_to_its_handler` (список, объект, null) |
| Тест отката после сдвига курсора | Сбой после `state.save()`, когда курсор в памяти уже назвал второй склад: в БД курсор с одним складом, свежесть второго не изменилась, повтор читает только второй | `test_a_failed_commit_after_the_cursor_moved_reads_that_warehouse_again` |
| Нули по ответу с нечитаемым SKU | Строка без распознаваемого `productID` — ошибка строки; нули на этом складе не восстанавливаются, прочитанные товары обновляются | `test_an_unreadable_product_id_restores_no_zeros` |
| Тест каталога с частичной загрузкой | Первая страница товаров записана, вторая падает: остатки отказываются (E3012) до `getProductStock` | `test_stock_refuses_after_a_catalogue_that_wrote_a_first_page_and_failed` |
| Склад «проверен» без строки нового SKU | `warehouse_freshness`: если у склада нет строки хотя бы для одного товара, который есть в Erply, — `None` (не проверен полностью) | `test_a_new_product_never_read_in_a_warehouse_leaves_it_not_fully_checked` |
| Тест границы часа квоты | Время остановлено: старт 08:50, ошибка 1002 в 09:10 — пауза до 10:00; следующий прогон не отправляет запросов | `test_the_quota_pause_counts_from_the_error_not_from_the_start` |

## Прогоны
`tools/check.ps1` — итог в журнале ревью.
