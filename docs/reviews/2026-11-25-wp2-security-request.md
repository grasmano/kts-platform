# Фокус основного ревью WP2 (безопасность)

Объект — изменения относительно коммита WP1 (`f5da9cc`): реализация `docs/WORK_PLAN.md` WP2.
Требования для сверки:
- `docs/SECURITY_BASELINE.md` §1, §3, §3.1, §4, §5, §6, §6.1, §7, §8, §9, §11, §13;
- `docs/DECISIONS.md` D-54;
- `docs/SCOPE_V1.md` CORE-02 … CORE-10;
- `docs/ACCEPTANCE_V1.md` S01–S10, S12–S13, S16–S17, P01–P02.

Где код:
- `app/core/auth/` — модели, сервис, зависимости и права;
- `app/core/security/` — пароли, TOTP и ключи, токены;
- `app/core/audit/` — журнал и версии настроек;
- `app/core/web/` — маршруты входа, учётной записи и администрирования, шаблоны;
- `app/core/middleware.py`, `app/core/files.py`, `app/core/settings_store.py`, `app/cli.py`,
  `app/worker.py`, `app/main.py`;
- `migrations/versions/0002_core_security.py` — таблицы, роль `kts_app`, права, функция
  `core.purge_audit_log()`;
- тесты: `tests/integration/test_auth_flows.py`, `test_account.py`, `test_web_security.py`,
  `test_journal.py`, `test_settings_errors.py`, `test_cli.py`, `tests/unit/test_files.py`.

Это ревью безопасности (профиль `deep`). Важнее всего:
- может ли какой-либо путь дать вход без второго фактора;
- обход прав или CSRF;
- фиксация сессии;
- утечки секретов и PII в журнал или лог;
- корректность прав роли БД;
- одноразовость и срок токенов;
- перебор паролей и кодов.

Не читать построчно: `requirements*.lock` (хеши; версии — в `pyproject.toml`) и
`app/core/security/common-passwords.txt` (данные, зарегистрированы в `docs/THIRD_PARTY.md`).
