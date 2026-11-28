# Фокус проверочного ревью WP2, цикл 5 (безопасность)

Проверяются находки из `docs/reviews/2026-11-28-wp2-security-verify-4.md`: 3 [P1], 1 [P2]. База
сравнения — `9ffbe4f` (весь WP2). Тесты — `tests/unit/test_files.py` (раздел «verification
cycle 4») и `tests/integration/test_wp2_verify.py` (раздел «verification cycle 4»).

## [P1]
1. **Типы содержимого, которые распознаёт openpyxl.**
   - Где: `files._check_content_types` — признак макросов ищется в каждом атрибуте и в тексте
     каждого элемента манифеста. `files._load_book` — после `read_manifest` ещё раз проверяет
     `ContentType` каждого `Default` и `Override` в том виде, как их разобрал openpyxl.
   - Тест: `test_a_macro_type_given_as_a_child_element_is_refused`.
2. **Лимиты до загрузки содержимого книги.**
   - Где: `files._load_book` — шаги `ExcelReader.read` закреплённого openpyxl 3.1.5 по одному,
     с проверками перед шагами, которые строят объекты в памяти:
     - таблица общих строк (часть — по манифесту, как у openpyxl): не больше 40 МБ и
       1 000 000 элементов `si` (потоковый подсчёт) — до `read_strings`;
     - книга и её связи: не больше 5 МБ — до `read_workbook`;
     - число объявленных листов (`find_sheets`) не больше 20, и каждая прочая XML-часть, кроме
       листов (они читаются потоком) и общих строк, не больше 5 МБ — до свойств, темы, стилей
       и листов.
   - Все решения (какая книга, какие листы, какие части) принимает openpyxl; добавлены только
     проверки. Лимиты выбраны под 512 МБ контейнера web и записаны в `files.py`.
   - Тесты:
     - `test_parts_loaded_whole_are_bounded_before_they_are_loaded` — для каждого лимита отказ
       наступает до загрузки стилей (подменённая `apply_stylesheet` падает, если её вызвали);
     - `test_too_many_sheets_are_refused_before_the_stylesheet_is_loaded`;
     - `test_the_stepwise_load_reads_what_load_workbook_reads` — пошаговая загрузка даёт те же
       листы и значения, что `load_workbook`;
     - `test_the_stepwise_load_follows_the_pinned_openpyxl` — версия закреплена;
     - `test_the_package_with_strings_and_styles_passes_and_reads_its_string` — контроль.
3. **Атомарность сброса MFA и записи журнала.**
   - Тест: `test_a_failed_journal_entry_rolls_back_that_account_reset` — запись журнала для
     второй учётной записи падает. Её сброс не зафиксирован (фактор на месте), сброс первой
     зафиксирован вместе со своим событием.

## [P2]
1. **Выпуск и использование ссылок сериализованы по пользователю.**
   - Где: `service.lock_user_links` — `pg_advisory_xact_lock(7301, user_id)` первым, до любых
     строк. Берут его `service.lock_for_token_change` (административный сброс пароля и 2FA,
     `reset-mfa --all`) и `service.lock_token_for_use` (`access_submit`: пользователь узнаётся
     чтением без блокировки, затем эта блокировка, затем токен `FOR UPDATE` с перечитыванием).
     Порядок везде: блокировка ссылок → токены → пользователь → сессии.
   - Тест: `test_issuing_and_using_links_of_one_user_wait_for_one_lock` — пока блокировка
     удержана, ждут оба: вход по ссылке и административный сброс (два ожидающих в
     `pg_stat_activity`). Без блокировки во входе по ссылке тест падает — проверено мутацией.

## Проверки
`tools/check.ps1` зелёный: 275 тестов, ruff, mypy strict, import-linter, pip-audit, gitleaks.
