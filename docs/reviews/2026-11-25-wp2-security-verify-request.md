# Фокус проверочного ревью WP2 (безопасность)

Проверяются находки из `docs/reviews/2026-11-25-wp2-security.md`: 22 [P1] и 7 [P2]. Ниже места
исправлений. Закрыты ли они — решает ревьюер.

## [P1]
1. **Логин БД приложения не привилегирован.** Логин `kts_web` (член `kts_app`).
   - Где: `deploy/dev/initdb/02-app-login.sh`; `compose.yml`; `tests/conftest.py`
     (`migrated_engine`); `tests/integration/conftest.py` (`app_engine`);
     `SECURITY_BASELINE.md` §9.
   - Тест: `test_journal.py::test_application_login_is_not_privileged`.
2. **Ссылка атомарно.**
   - Где: `app/core/auth/service.py` (`inspect_token(lock=True)`); `auth_routes.access_submit`.
   - Тест: `test_wp2_hardening.py::test_a_link_has_exactly_one_winner`.
3. **TOTP и резервный код без двойного принятия.** Блокировка строки пользователя
   (`lock_user`) перед `verify_totp`; `use_recovery_code` — `UPDATE … RETURNING`.
   - Тесты: `test_one_totp_code_is_accepted_once…`, `test_a_recovery_code_is_spent_once…`.
4. **Счётчик неудач под блокировкой строки.**
   - Тест: `test_parallel_failures_are_all_counted`.
5. **Общая атомарная квота по IP**, в том числе на ввод кода.
   - Где: `service.reserve_ip_attempt` (своя транзакция и advisory lock); `auth_routes.ip_quota_ok`
     во всех формах с реквизитами.
   - Тесты: `test_ip_quota_has_no_overshoot…`, `test_second_factor_checks_count…`.
6. **Блокировка перед проверкой реквизитов** в ссылке сброса 2FA, смене пароля и
   переподтверждении.
   - Где: `auth_routes.access_submit`, `account_routes.reconfirm_user`.
   - Тесты: `test_locked_account_cannot_…`.
7. **Новый токен текущей сессии при смене пароля** и смене факторов, без продления срока.
   - Где: `service.rotate(extend=False)`.
   - Тест: `test_password_change_invalidates_a_copy_of_the_cookie`.
8. **`reset-mfa --all` и у отключённых.**
   - Где: `app/cli.py`.
   - Тест: `test_cli.py::test_reset_mfa_all_also_clears_deactivated_accounts`.
9. **Ротация не обрывает подключение TOTP**: подключаемый секрет перешифровывается.
   - Тест: `test_rotation_keeps_an_open_enrolment`.
10. **Имя сотрудника не в журнале.**
    - Где: `admin_routes.update_user`.
    - Тест: `test_display_name_is_not_copied_into_the_journal`.
11. **Истекшие и использованные ссылки журналируются по пользователю и считаются неудачей.**
    - Тест: `test_expired_link_is_journalled_for_its_user_and_counted`.
12. **Неудачи подключения 2FA в журнале.**
    - Тест: `test_enrolment_failure_is_journalled`.
13. **Отказ в самосбросе 2FA в журнале.**
    - Тест: `test_own_mfa_reset_refusal_is_journalled`.
14. **Формы — модели с `extra="forbid"`.**
    - Где: `app/core/web/forms.py`, все POST-маршруты.
    - Тест: `test_unknown_form_field_is_refused_and_changes_nothing`.
15. **Неизвестная роль ничего не создаёт.**
    - Где: `service.resolve_roles` до вставки.
    - Тест: `test_unknown_role_creates_no_user`.
16. **Коммит до ответа.**
    - Где: `deps.DB = Depends(get_db, scope="function")`.
    - Тест: `test_transaction_commits_before_the_response`.
17. **Фильтр журнала по действию** — в просмотре, страницах и выгрузке.
    - Тест: `test_journal_filters_by_action_and_by_tallinn_day`.
18. **Фильтр по суткам Europe/Tallinn.**
    - Где: `admin_routes.local_day_start`.
    - Тест: тот же.
19. **Настройка языка действует.**
    - Где: `app/core/language.py`; `errors.request_language`; сброс кэша при изменении.
    - Тест: `test_default_language_setting_takes_effect`.
20. **Манифест типов разбирается целиком** (defusedxml, бюджет 2 МБ, любая кодировка).
    - Где: `app/core/files.py`.
    - Тесты: `tests/unit/test_files.py` (UTF-16, макрос после 1 МБ, entity-бомба).
21. **Лимиты листов и строк.**
    - Тесты: `test_twenty_sheets_pass…`, `test_more_than_200000_rows_are_refused`.
22. **Матрица S06 для изменяющих маршрутов.**
    - Тест: `test_wp2_hardening.py::test_write_actions_need_their_permission`.

## [P2]
23. **CSRF публичных форм — только double-submit cookie** (`deps.csrf_public`), форм с сессией —
    токен сессии (`csrf_session`).
    - Тест: `test_public_form_works_with_a_live_session_cookie`.
24. **Страница 403 без отсоединённых ORM-объектов.** `AuthContext` хранит простые значения.
    - Тест: `test_forbidden_page_renders_for_a_browser`.
25. **CSRF-поиск в БД — вне цикла событий** (`run_in_threadpool`).
26. **Только ASCII-цифры TOTP.**
    - Тест: `test_non_ascii_digits_are_just_a_wrong_code`.
27. **Выгрузка сверх 5000 — отказ, а не обрезка.**
    - Тест: `test_export_over_the_limit_is_refused_not_truncated`.
28. **Невозможные даты и `9999-12-31` — 422.**
    - Тест: `test_impossible_dates_are_an_error`.
29. **Тест выхода проверяет копию cookie до и после.**
    - Тест: `test_logout_really_ends_the_server_session`.

Новая зависимость: `defusedxml==0.7.1` (и `types-defusedxml` для разработки). Lock-файлы
перегенерированы. Не читать построчно: `requirements*.lock`, `app/core/security/common-passwords.txt`.
