# Фокус проверочного ревью WP3 (перенос модуля Logistics Audit)

Проверяются 20 находок основного ревью `docs/reviews/2026-11-29-wp3.md`: 15 [P1] и 5 [P2]. Все
исправлены, ни одна не оспорена. Решение — D-58 в `docs/DECISIONS.md`.

База — `9100485`, как у основного ревью. Исправления не закоммичены: они в рабочей копии поверх
`f1d4c05`. Модель — `gpt-6.2-sol`, high.

## [P1]

1. **Том для файлов модуля.**
   - `Dockerfile`: каталог `/srv/kts/data` принадлежит `kts` (создаётся до `USER`),
     `ENV KTS_LA_DATA_DIR=/srv/kts/data/logistics_audit`.
   - `compose.yml`: именованный том `uploads:/srv/kts/data` у `web` и `worker`.
   - Тест: `tests/unit/test_deploy_config.py`. Проверено сборкой образа: процесс с uid 10001
     пишет в том.
2. **Частота загрузок (CORE-03).**
   - Ядро: `core.rate_event` (миграция `0005`), `service.reserve_action` — своя транзакция под
     advisory-блокировкой, как у квоты входа по IP.
   - Модуль: `workflow.reserve_upload` — 60 загрузок в минуту на человека. Это первый шаг
     маршрута после прав, до проверки длины и до разбора формы. Отказ — 429 `E1008`, журнал
     `import.rejected`.
   - Тест: `test_uploads_over_the_minutes_quota_are_refused_before_the_body_is_read`.
3. **CSRF загрузки без разбора формы.**
   - Ядро: `csrf_session_header`, `WriteUpload` — токен только из заголовка.
   - Маршрут `POST /api/logistics-audit/imports` использует `WriteUpload`.
   - Тест: `test_an_upload_takes_its_token_from_the_header_only` — `Request.form` не вызывается,
     ответ 403 `E1004`.
4. **Лишние поля JSON.** Все модели тел модуля наследуют `Command` с `extra="forbid"`. Тест:
   `test_an_unknown_field_refuses_the_change_instead_of_being_ignored` — 422, пороги не изменились,
   записей журнала модуля нет.
5. **Содержимое файла в сообщениях об ошибках.**
   - E2005: неожиданные и повторённые столбцы — буквами столбцов.
   - E2016: лишние листы — номерами.
   - E2008: лист — номером.
   - Имена отсутствующих колонок и листов — константы формата, они остаются.
   - Тексты каталога обновлены; ожидания тестов импортёров пересчитаны вручную: `J`, `AA`, `S`,
     листы `1` и `3`.
6. **Ожидание блокировки импорта и `statement_timeout`.** `locks.exclusive`: `SET
   statement_timeout = 0` только на соединении блокировки на время ожидания, затем `RESET`. Тест:
   `test_an_import_waits_for_the_lock_longer_than_the_statement_timeout` — таймаут 300 мс, ожидание
   1 с, таймаут соединения восстановлен.
9. **Смена языка.** `app/core/web/static/js/app.js` вызывает `window.KtsKeepers` до перезагрузки,
   как в старой оболочке; сбой одного хранителя не останавливает остальных и переключение. Тест:
   `test_language_switch_lets_every_module_keep_its_screen_first`.
10. **Один действующий прайс на дату.**
    - Частичный уникальный индекс `uq_tariff_version_active_start` (миграция `0004`, модель).
    - Конфликт при активации — штатный `E2… TARIFF_START_TAKEN`.
    - Тест: `test_r068_two_activations_at_once_leave_one_version_in_force`.
11. **Порядок строк счёта.** У всех коллекций ORM модуля задан `order_by`: строки файла, затем
    id; у связей анализа — id. Тест: `test_collections_come_in_the_files_order_not_the_databases`.
12. **Режим «Все» без постраничной выборки.**
    - Параметр `all` из API удалён, `page_size` ≤ 500.
    - Экран в режиме «Все» запрашивает страницы по 500 подряд (`screen.js`).
    - Тесты: `test_r120_the_server_always_pages` и харнесс `page_size`.

### Сверка паритета (13–17)

13. **Предусловия приёмки.** `snapshot.acceptance_problems` проверяет каждую сторону:
    - анализ выполнен;
    - загружено не меньше 8 счетов и 22 файлов заказов (L01);
    - есть выводы;
    - в отчёте есть строки.

    Тест сверяет ревизию старого репозитория (`a6955ac`) и неизменённый `app/`. Пробный прогон на
    других файлах (`KTS_LA_PARITY_SOURCES`) приёмкой не считается.
14. **Даты в отчёте.** Ячейка-дата (полночь) сравнивается как дата; пропускается только время
    суток.
15. **Ссылки.** Ссылка — хэш всех значений целевой строки, рекурсивно. Локатор нужен только для
    пары при диагностике.
16. **Колонки.** Несовпадение набора колонок проваливает сверку, кроме принятых по имени
    (`ACCEPTED_COLUMN_DIFFERENCES`, пусто).
17. **Пути в выводе.** `TimeoutExpired` и `OSError` запуска ловятся, вывод — фиксированный текст.

Тесты 14–17 и предусловий — `tests/unit/test_la_parity.py`, в том числе ссылка на курс другого
дня на SQLite в памяти.

## [P2]

7. **Неснятая блокировка.** `locks._release`: если снятие не подтверждено, соединение
   исключается из пула (`invalidate`). Тест:
   `test_a_lock_not_confirmed_released_takes_its_connection_out_of_the_pool`.
8. **Транзакция авторизации.** Права модуля (`context._signed_in`) завершают транзакцию входа до
   работы маршрута; отметка последнего визита пишется в конце запроса, своей транзакцией. Тест:
   `test_a_long_check_runs_with_no_transaction_of_the_request_left_open`. Проверено откатом: без
   `commit` тест видит одну сессию `idle in transaction`.
18. **Проверка цифр.** Срок хранения и объявленная длина загрузки принимают только ASCII-цифры
    (`²` и `٣٠` отклоняются). Тесты: в `test_retention.py` и
    `test_a_declared_length_in_other_digits_is_a_validation_error`.
19. **Копия, которую не удалось удалить.** `retention._remove` не прерывает удаление при
    `OSError`. Каждое следующее удаление убирает копии, которых нет среди файлов, под блокировкой
    импорта (`remove_orphan_copies`). Тест:
    `test_r097_a_copy_that_could_not_be_removed_goes_with_the_next_deletion`.
20. **Кэш статики модуля.** `SecurityMiddleware(static_prefixes=…)` включает
    `/logistics-audit/static/`: `no-cache` с ETag. Тест в `test_web_shell.py` — 304 по
    `If-None-Match`.

## Прогоны
- `tools/check.ps1` — итог в записи журнала ревью.
- Сверка паритета на реальных файлах (D-57) после исправлений — итог в D-58.
