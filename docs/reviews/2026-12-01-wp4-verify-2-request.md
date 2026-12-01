# Фокус проверочного ревью WP4, цикл 2

Проверяются находки цикла 1 `docs/reviews/2026-12-01-wp4-verify.md`: 19 [P1], 1 [P2]. Пункты,
признанные там RESOLVED (1, 4, 8, 14, 15, 16, 21), не перепроверять. Решение — D-66, раздел
«Цикл 2». База — `4230155`; исправления цикла 1 — `0d1f014`, цикла 2 — следующим коммитом.
Модель — `gpt-6.2-sol`, high. Тесты — `tests/integration/test_erply_review_fixes_2.py`, если не
указано другое.

| Находка цикла 1 | Исправление | Тест |
|---|---|---|
| Замена реквизитов между чтениями worker — нет теста | Тест: во время расшифровки другая сессия активирует непроверенную версию; worker использует прочитанную | `test_a_replacement_between_the_workers_reads_cannot_slip_in` |
| Смена аккаунта и старт синхронизации не сериализованы | Старт прогона берёт ту же блокировку `core.integration_credential:erply`, что и смена реквизитов, и сверяет аккаунт активной версии с аккаунтом клиента (иначе E3014, ничего не отправлено). `replace(..., item)` под той же блокировкой заново проверяет `bound_account` | `test_a_run_started_meanwhile_binds_…`, `test_a_run_whose_credentials_name_another_account_does_not_start` |
| Пустая база привязана к неудачной попытке | `bound_account` — только по прогону, который идёт или зафиксировал хотя бы одну страницу (`counts` не пусто) | `test_a_first_attempt_that_wrote_nothing_binds_no_account` |
| Продолжение ночной сверки закупок двигает метку | Право двигать `erply_since` решает движок по параметрам всего прогона (`window_days`), не шаг | `test_a_resumed_reconciliation_keeps_the_incremental_mark` |
| Открытые резервы вне окна начальной загрузки | Полный прогон продаж читает все незакрытые документы без дат (`getUnfulfilledDocuments=1`, документированный фильтр; какие документы резервируют — Q-04) | `test_unfulfilled_documents_are_read_whatever_their_date_on_a_full_run` |
| Обновление резервов по меняющемуся списку | Список ID фиксируется в курсоре при начале шага; продолжение идёт по нему (общий `_reread`) | `test_the_reserve_refresh_resumes_its_own_fixed_list` |
| Старые PO, выпавшие из выборки открытых | Ночью: локально открытые `PRCORDER`, которых нет в выборке открытых, перечитываются по `ids`; не вернувшиеся — удалены | `test_an_open_order_that_left_the_open_selection_is_read_again` |
| Ошибочный ID ломает страницу | `_safe_id` при сборе увиденных ID | `test_a_document_with_a_bad_id_does_not_take_its_page_down` |
| Курсор брошенного прогона теряется при смене режима | Продолжается последний незавершённый прогон **того же режима**, даже если между ними был прогон другого режима; все брошенные `running` закрываются | `test_an_interrupted_incremental_run_resumes_after_a_nightly_run` |
| Нет теста отката транзакции склада | Тест: фиксация второго склада падает после обновления курсора в памяти; повтор запрашивает только его | `test_a_warehouse_whose_transaction_failed_is_read_again` |
| Повреждённый ответ как пустой склад | `_records`: нужен список записей-словарей; `recordsTotal` любого типа сверяется с числом записей; иначе E3013 | `test_a_damaged_stock_answer_is_not_an_empty_warehouse` (3 случая) |
| Ведущие нули в точности | `allowlist.decimal` считает дробные знаки той же функцией, что и `StrictNumeric` | `test_precision_is_counted_like_the_column_type` |
| Отсутствующее количество → ноль | У названного товара `amountInStock` обязателен; без него — ошибка строки, прежнее значение | `test_a_named_product_without_a_quantity_keeps_its_stock_and_its_time` |
| Готовность каталога в задаче остатков | `sync_stock` требует успешного прогона каталога (`last_success_at`), не только строк | `test_stock_needs_a_successful_catalogue_not_just_some_rows` |
| Свежесть склада при непроверенной строке | `checked_at` обновляется только у строк, прочитанных в этот раз; `warehouse_freshness` — по товарам, которые есть в Erply | тот же тест (метки времени) |
| Пауза 1002 для уже поставленных задач | `erply.account_state.quota_until` (миграция `0011`) — от времени ошибки до следующего часа; старт любого прогона аккаунта проверяет её до запросов; расписание читает её же | `test_the_quota_pause_stops_queued_jobs_and_counts_from_the_error` |
| Ключ активной версии | Worker и страница передают набор версий ключа; `schedule.blocked` проверяет `key_id` рабочей версии; причина блокировки видна на странице | `test_no_schedule_without_the_key…` (`tests/integration/test_erply_review_fixes.py`) |
| Пауза от окончания прогона | `dataset_freshness.last_finished_at`; пауза 15 мин — от него | тот же тест |
| Очередь в «следующем запуске» | `DatasetStatus.queue`: «в очереди» / «идёт сейчас» вместо времени | `test_a_queued_data_set_shows_the_queue_not_a_time` |
| [P2] Дедупликация ручного и планового запуска | И такт, и «Запустить сейчас» берут транзакционную блокировку `erply.queue:<тип>` перед проверкой очереди и постановкой | последовательные тесты очереди; гонку двух транзакций проверяет сама блокировка PostgreSQL |

## Прогоны
`tools/check.ps1` — итог в журнале ревью.
