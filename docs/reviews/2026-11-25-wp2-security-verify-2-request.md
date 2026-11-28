# Фокус проверочного ревью WP2, цикл 2 (безопасность)

Проверяются находки из `docs/reviews/2026-11-25-wp2-security-verify.md`: 12 [P1] и 3 [P2]. Ниже
места исправлений. Закрыты ли они — решает ревьюер. Новые тесты — в
`tests/integration/test_wp2_verify.py`, если не указано иное.

## [P1]
1. **Квота и блокировка при подтверждении нового TOTP.**
   - Где: `auth_routes.enroll_submit` — квота по IP, блокировка строки пользователя, отказ при
     блокировке, неверный код считается неудачей (`fail`), пятая неудача блокирует и завершает
     сессии.
   - Тесты: `test_wrong_enrolment_codes_are_counted_and_lock_the_account`,
     `test_a_locked_account_cannot_finish_enrolment`, `test_enrolment_codes_take_the_ip_quota`.
2. **Подключаемый TOTP гасится атомарно.**
   - Где: `service.relock_session` — после блокировки пользователя строка сессии блокируется и
     перечитывается, хеш токена сверяется с cookie. Проигравший параллельный запрос получает
     перенаправление и сессию победителя не трогает. Так же в `mfa_submit`.
   - Тест: `test_parallel_enrolment_confirmations_have_one_winner`.
3. **IP только от доверенного прокси.**
   - Где: `Dockerfile` — убран `--forwarded-allow-ips *`. Uvicorn доверяет заголовкам только от
     `FORWARDED_ALLOW_IPS` (по умолчанию 127.0.0.1 и ::1, сам контейнер). Адрес Caddy — в WP8
     (`WORK_PLAN.md`, WP8).
   - Тест: `tests/unit/test_deploy_config.py`.
4. **CSRF-токен только в заголовке.**
   - Где: `forms.FormModel.csrf_token` необязателен; наличие и значение проверяет зависимость CSRF.
   - Тест: `test_a_session_form_with_the_csrf_token_only_in_the_header_works`.
5. **Полный срок сессии после входа по резервному коду.**
   - Где: `enroll_submit` — переход `ENROLLMENT` → `ACTIVE` с `extend=True`; смена фактора внутри
     активной сессии — по-прежнему `extend=False`.
   - Тест: `test_after_a_recovery_code_and_a_new_totp_the_session_has_the_full_term`.
6. **Аварийный сброс удаляет незавершённые секреты.**
   - Где: `cli.reset_mfa_all`; `cli.rotate_totp_key` у отозванных и истекших сессий секрет
     удаляет, а не расшифровывает.
   - Тест: `test_after_a_lost_key_reset_the_next_rotation_succeeds`.
7. **Ротация не перезаписывает изменившийся секрет.**
   - Где: `cli.rotate_totp_key` — `SELECT … FOR UPDATE` пользователей, затем сессий (тот же
     порядок, что у веб-запросов).
   - Тест: `test_rotation_waits_for_a_parallel_change_and_keeps_it`.
8. **Открытие просроченной или использованной ссылки журналируется.**
   - Где: `auth_routes.access_page` — запись по пользователю (`step: opened`) отдельной
     транзакцией, после освобождения соединения запроса. Неудачей не считается: это не
     отправленный реквизит.
   - Тест: `test_opening_a_link_that_no_longer_works_is_journalled`.
9. **Строки считаются по связям книги.**
   - Где: `files._sheet_parts` — книга по `_rels/.rels` (должна быть `xl/workbook.xml`), листы по
     `xl/_rels/workbook.xml.rels` по правилам OPC; цели вне пакета и пустые связи отклоняются; плюс
     все части `xl/worksheets/`.
   - Тесты: `tests/unit/test_files.py` — `test_rows_of_a_sheet_outside_the_worksheets_folder…`,
     `test_a_sheet_link_outside_the_package…`, `test_a_workbook_part_other_than…`.
10. **POST-матрица и для аудитора.**
    - Тест: `test_wp2_hardening.py::test_write_actions_need_their_permission` — параметры
      `supply_planner.approver` и `core.auditor`; выгрузка журнала аудитору разрешена. После отказов
      проверяется отсутствие изменений: роли, токены, имя, активность, блокировка, настройки,
      сессия цели.
11. **Перечислитель обходит действующие маршруты.**
    - Где: `test_web_security.app_routes` — через `fastapi.routing.iter_route_contexts` (полный
      путь и зависимости с уровня роутера). Не-API маршруты — только `/static`.
    - Тест: `test_the_enumerator_sees_every_route` — известные маршруты и все публичные найдены,
      маршрутов ≥ 30. Анонимный POST на маршрут сессии отклоняется проверкой CSRF (403 E1004) —
      тест это различает.
12. **Пароль логина как SQL-литерал.**
    - Где: `deploy/dev/initdb/02-app-login.sh` — переменная psql `:'app_password'` и
      `format(%L)` через `\gexec`, heredoc в кавычках, `VERBOSITY=terse`; `tests/conftest.py` —
      `psycopg.sql.Literal`.
    - Проверено вручную на dev-кластере: пароль `it's a \ test $x`, повторный запуск идемпотентен.

## [P2]
1. **Второе соединение при удержании первого.**
   - Где: квота — зависимость `IpQuota`, объявленная раньше зависимости входа: сессия SQLAlchemy
     берёт соединение лениво, квота успевает вернуть своё. Запись об отказе в доступе — в
     обработчике `Forbidden`, когда сессия запроса уже закрыта. Обработчики CSRF и отказа пишут
     журнал через пул потоков.
   - Тест: `test_web_security.py::test_the_ip_quota_is_reserved_before_the_session_is_read`.
2. **Языковой кэш без синхронного запроса в цикле событий.**
   - Где: `language.py` — чтение значения без БД; обновление в ASGI-middleware `LanguageRefresh`
     в пуле потоков; health-проверки пропускаются.
   - Тест: `test_default_language_setting_takes_effect` (прежний).
3. **Неподдерживаемая кодировка XML.**
   - Где: `files._parse`, `files._count_rows` — `LookupError` и `ValueError` → `NOT_A_WORKBOOK`.
   - Тест: `test_an_unknown_xml_encoding_is_a_file_error`.

## Проверки
`tools/check.ps1` зелёный: 242 теста, ruff, mypy strict, import-linter, pip-audit, gitleaks.
