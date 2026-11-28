# Фокус проверочного ревью WP2, цикл 4 (безопасность)

Проверяются находки из `docs/reviews/2026-11-28-wp2-security-verify-3.md`: 8 [P1], 1 [P2],
1 [P3]. База сравнения — `9ffbe4f` (весь WP2). Тесты — в
`tests/integration/test_wp2_verify.py` (раздел «verification cycle 3») и
`tests/unit/test_files.py`.

## Проверка XLSX: другой подход (P1 №2–6)
Пять из восьми [P1] цикла 3 — расхождения между тем, как валидатор повторял логику openpyxl, и
самим openpyxl:
- выбор книги по манифесту, в том числе через дочерние элементы `Override`;
- запись номера строки;
- повторные номера;
- разбор `dimension`;
- абсолютные цели листов.

Копия логики чужого парсера будет расходиться и дальше. Поэтому `app/core/files.py` переделан:
- контейнер, как прежде, проверяется до любого парсера: размер, сигнатура, число записей,
  объём, коэффициент сжатия, макросы по разобранному манифесту (defusedxml);
- листы и строки считает тот читатель, которым пользуются импортёры: openpyxl в режиме
  read-only (он сам разбирает XML через defusedxml, `openpyxl.xml.DEFUSEDXML`):
  - листов (`sheetnames`) не больше 20; книга без читаемого листа отклоняется;
  - физические элементы `row` каждой части, которую openpyxl открывает как лист (точное имя
    `_worksheet_path`, по разу на лист), считаются без чтения номеров;
  - строки, которые openpyxl отдаёт: наибольшее из выданного `iter_rows` (с пропусками) и
    `max_row` (из `dimension`). Обход останавливается за лимитом, так что разбор ограничен.
- Собственный разбор связей, манифеста книги и `dimension` удалён, вместе с регулярным
  выражением из №5.

Тесты (`test_files.py`):
- `test_the_limits_apply_to_the_workbook_the_reader_opens` — книга через атрибут и через
  дочерний элемент `Override`;
- `test_a_row_number_in_a_form_the_reader_accepts_counts` — `" 200001"`, `"+200001"`;
- `test_repeated_row_numbers_still_count_as_physical_rows`;
- `test_an_absolute_sheet_target_is_counted_on_the_member_the_reader_opens`;
- `test_a_long_malformed_dimension_is_checked_quickly`;
- `test_a_workbook_without_a_readable_sheet_is_refused`;
- прежние тесты пропусков, `dimension`, двух листов на одну часть и границы 200 000.

## [P1]
1. **Cookie при нераспознанном токене.**
   - Где: `main.on_not_authenticated` больше не удаляет cookie. Удаляют его только явный выход
     и возврат на вход после блокировки.
   - Тест: `test_a_request_with_a_just_rotated_token_leaves_the_cookie_alone` — запрос со старым
     cookie после ротации, для HTML и JSON: `Set-Cookie` нет. С прежним кодом тест падает
     (мутация).
7. **Журнал аварийного сброса по каждой учётной записи.**
   - Где: `cli.reset_mfa_all` — `auth.mfa` с `reason: emergency_reset` в транзакции сброса
     пользователя, включая отключённых. Сводная `core.mfa_reset_all` осталась в конце.
   - Тест: `test_the_emergency_reset_journals_each_account_with_its_reset`.
8. **Оба счётчика после успеха.**
   - Тест: `test_a_successful_reconfirmation_ends_the_run_but_keeps_the_history` — для новых
     резервных кодов и для смены пароля: после «ошибки → успех» `failed_attempts == 0`,
     `failures_since_login` сохранён.

## [P2]
1. **Порядок блокировок административного сброса.**
   - Где: `service.lock_for_token_change` — неиспользованные токены, затем пользователь. Работает
     в `admin_routes.password_reset`, `admin_routes.mfa_reset` и `cli.reset_mfa_all`.
   - Тест: `test_the_admin_mfa_reset_takes_locks_in_the_order_of_a_link_in_use`. С прежним
     порядком тест падает (мутация).

## [P3]
1. `123456` в `test_account.py` заменён на `abcdef`.

## Проверки
`tools/check.ps1` зелёный: 265 тестов, ruff, mypy strict, import-linter, pip-audit, gitleaks.
