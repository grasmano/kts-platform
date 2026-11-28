# Фокус проверочного ревью WP2, цикл 3 (безопасность)

Проверяются находки из `docs/reviews/2026-11-28-wp2-security-verify-2.md`: 6 [P1], 5 [P2],
1 [P3]. Ниже места исправлений. Закрыты ли они — решает ревьюер. Тесты — в
`tests/integration/test_wp2_verify.py` (раздел «verification cycle 2»), если не указано иное.

## [P1]
1. **Проигравший параллельный запрос не трогает cookie.**
   - Где: `auth_routes.stale_session` — перенаправление на `/` без `Set-Cookie`.
   - Тест: `test_parallel_enrolment_confirmations_have_one_winner` проверяет `Set-Cookie` обоих
     ответов: у победителя новый токен, у проигравшего — ничего.
2. **Серия неудач сбрасывается после успешной проверки.**
   - Где: `service.register_success` (сбрасывает `failed_attempts`, но не `failures_since_login`
     — их пользователь видит, D-54). Вызывается в `confirm_enrollment`, при переподтверждении
     паролем и кодом (`second_factor_confirmed`) и после верного текущего пароля при смене пароля.
     Верный пароль на шаге входа серию не сбрасывает.
   - Тест: `test_a_confirmed_enrolment_ends_the_run_of_failures`.
3. **Проверяется та книга, которую откроет openpyxl.**
   - Где: `files._check_content_types` — `Override` с типом книги (`XLSX`, `XLTX`, `XLSM`,
     `XLTM` из `openpyxl.xml.constants`) допускается только для `/xl/workbook.xml`. Вместе с
     проверкой `_rels/.rels` оба источника называют одну часть. Без такого `Override` openpyxl
     сам берёт `/xl/workbook.xml` или отказывает.
   - Тест: `tests/unit/test_files.py::test_a_workbook_declared_elsewhere_in_the_manifest_is_refused`.
4. **Повторная цель листа.**
   - Где: `files._sheet_parts` — два объявления на одну часть отклоняются
     (`ARCHIVE_SUSPICIOUS`). Части `xl/worksheets/` вне объявлений считаются один раз.
   - Тест: `test_two_sheets_on_one_part_are_refused`.
5. **Строки разреженного листа.**
   - Где: `files._count_rows` — считается наибольшее из номера строки (`r`, а без него —
     следующий номер, как у openpyxl) и последней строки `dimension`.
   - Проверено на самом openpyxl 3.1.5 (`test_the_importer_reads_gaps_and_the_declared_range`):
     `iter_rows` отдаёт пропущенные строки до номера `r`. Хвост до `dimension` при `iter_rows`
     не отдаётся, но `max_row` его сообщает; импортёр, читающий по `max_row`, получит его. Поэтому
     `dimension` учитывается.
   - Тесты: `test_rows_the_importer_would_fill_in_count_against_the_limit`,
     `test_a_sparse_sheet_ending_at_the_limit_passes`.
6. **S01 отдельно от CSRF.**
   - Где: `deps.csrf_session` — без действующей сессии запрос с собственным Origin отклоняется как
     «не выполнен вход» (`NotAuthenticated`: 401 или переход на вход) до чего-либо ещё. Чужой
     Origin и неверный токен у живой сессии — по-прежнему 403 (S05).
   - Тест: `test_web_security.py::test_every_non_public_route_refuses_anonymous_access` — для
     всех методов только 303 на `/login` или 401 с `E1006`.

## [P2]
1. **Время сессии пишется после блокировки пользователя.**
   - Где: `deps._context` откладывает `touch`, `deps.get_db` применяет его после работы
     маршрута, перед коммитом. Строка сессии блокируется последней.
   - Тест: `test_the_session_row_is_written_only_after_the_user_row_is_locked` (пока запрос ждёт
     строку пользователя, строка сессии берётся `FOR UPDATE NOWAIT`). С прежним кодом тест падает
     (`LockNotAvailable`) — проверено мутацией.
2. **Порядок блокировок сброса MFA.**
   - Где: `cli.reset_mfa_all` — транзакция на пользователя: неиспользованные токены → пользователь
     → сессии, как у запроса со ссылкой. Ссылка печатается после коммита своей транзакции.
     `cli.rotate_totp_key` — транзакция на строку, одна блокировка: команда не держит блокировку,
     ожидая другую. Ошибка посередине оставляет предыдущие строки готовыми; повторный запуск
     доделывает.
   - Тест: `test_the_mfa_reset_takes_locks_in_the_order_of_a_link_in_use`. С прежним порядком тест
     падает по `lock_timeout` — проверено мутацией.
3. **Истечение по бездействию при ротации.**
   - Где: `cli.rotate_totp_key` — условия входа: отозвана, истёк срок или бездействие дольше
     `session_idle_minutes`.
   - Тест: `test_rotation_drops_the_pending_secret_of_an_idle_session`.
4. **Граница 200 000 строк.**
   - Тест: `test_files.py::test_200000_rows_pass` — ровно 200 000 строк.
5. **Гонка без `sleep`.**
   - Тест: `test_parallel_enrolment_confirmations_have_one_winner` — `threading.Barrier` в
     `lock_user`: оба запроса прошли CSRF и загрузили сессию, ни один не держит пользователя.

## [P3]
1. Неверный код в тестах — `abcdef`: проходит модель формы, но не TOTP (только цифры) и не
   резервный код (10 символов). Заменено во всех тестах.

## Проверки
`tools/check.ps1` зелёный: 253 теста, ruff, mypy strict, import-linter, pip-audit, gitleaks.
