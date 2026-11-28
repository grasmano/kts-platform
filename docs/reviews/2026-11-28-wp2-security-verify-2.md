# Ревью Codex: wp2-security-verify-2

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 13:21 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-25-wp2-security-verify-2-request.md` |
| База | HEAD (9ffbe4f) |
| Файлов в снимке | 163; изменений относительно базы: 87 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 29%] ........................................................................ [ 59%] ........................................................................ [ 89%] ..........................                                               [100%] 242 passed in 523.40s (0:08:43) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

По нумерации фокуса: P1 №1, 2, 9, 11 — PARTIALLY RESOLVED; P1 №3–8, 10, 12 и P2 №1–3 — RESOLVED. Вывод основан на текущих требованиях, коде и тестах; указанные 242 теста повторно не запускались. Незакрытые P1 блокируют WP2.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Не удаляйте cookie победившего запроса — <snapshot>\app\core\web\auth_routes.py:107-109
  P1 №2 — PARTIALLY RESOLVED. Повторное подтверждение больше не выпускает второй комплект кодов, но `stale_session()` отправляет удаление `__Host-kts_session`. Если браузер получит этот ответ после успешного, он удалит уже новый токен и пользователь потеряет вход. Тест использует два независимых клиента и проверяет строку БД, поэтому этого не замечает. Ответ проигравшего запроса не должен менять cookie; это стоит проверить по `Set-Cookie` обоих ответов. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P1] Сбрасывайте серию неудач после подтверждения нового TOTP — <snapshot>\app\core\web\auth_routes.py:461-466
  P1 №1 — PARTIALLY RESOLVED. Квота и блокировка на пятой ошибке работают, но после входа по резервному коду четыре неверных подтверждения и одно верное оставляют `failed_attempts == 4`: успешная ветка вызывает только `rotate()`. Следующая ошибка блокирует пользователя, хотя после успешного подтверждения она первая. То же происходит при перепривязке в активной сессии. Сбрасывать нужно счётчик последовательных ошибок, не историю неудач для показа пользователю. [SECURITY_BASELINE.md:70–72](docs/SECURITY_BASELINE.md#L70-L72)

- [P1] Сверяйте часть книги с той, которую откроет openpyxl — <snapshot>\app\core\files.py:136-140
  P1 №9 — PARTIALLY RESOLVED. Проверка находит книгу по `_rels/.rels`, а закреплённый openpyxl 3.1.5 выбирает её по типу содержимого из `[Content_Types].xml` (`_find_workbook_part`). Если эти источники указывают на разные части, проверяются листы одной книги, а импортёр открывает другую. Тест альтернативной книги меняет только `_rels/.rels` и расхождение не проверяет. Принимать следует только однозначное объявление одной и той же книги для валидатора и импортёра. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Считайте строки каждого объявленного листа — <snapshot>\app\core\files.py:152-154
  По P1 №9 множество `parts` убирает повторные цели, тогда как openpyxl создаёт лист для каждого объявления в книге. Если два листа с разными именами ссылаются на одну часть со 100 001 строкой, проверка насчитает 100 001, а при чтении обоих листов получится 200 002 — больше лимита 200 000. Нужно либо отклонять повторную цель листа, либо учитывать её для каждого объявления; обычный лист при дополнительном обходе каталога повторно учитывать не нужно. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Учитывайте строки, возвращаемые при чтении разреженного листа — <snapshot>\app\core\files.py:162-166
  По P1 №9 `_count_rows()` считает XML-элементы `row`, но openpyxl в режиме `read_only` при обычной итерации возвращает и пропущенные строки до следующего номера строки, а также до объявленной нижней границы листа. Поэтому даже один лист без неоднозначных связей может пройти проверку и дать импортёру больше 200 000 строк. Проверка границы должна учитывать диапазон, который будет читать импортёр, а не только число сериализованных элементов. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Отделите проверку анонимного доступа от отказа CSRF — <snapshot>\tests\integration\test_web_security.py:151-155
  P1 №11 — перечисление маршрутов исправлено, но проверка приёмки остаётся частичной. Ветка `403 E1004` доказывает только отказ CSRF: до зависимости входа выполнение не дошло. Между тем S01 требует для непубличного маршрута 401 или перехода на вход. Оставьте проверку 403 для S05 и отдельно проверьте отказ именно зависимости входа; если 403 должен стать штатным внешним ответом S01 для POST, согласуйте это исключение в критерии, а не только в тесте. [ACCEPTANCE_V1.md:28–32](docs/ACCEPTANCE_V1.md#L28-L32)

- [P2] Обновляйте время сессии после захвата блокировки пользователя — <snapshot>\app\core\auth\deps.py:145-148
  Заявленный для ротации порядок «пользователь → сессия» не всегда соблюдается веб-запросом. Если с последнего касания прошла минута, `touch()` меняет `last_seen_at`, а следующий ORM-запрос при стандартном autoflush записывает сессию ещё до `lock_user()`. При одновременной ротации ключа и подтверждении перепривязки CLI может удерживать пользователя и ждать сессию, а POST — наоборот; PostgreSQL прервёт одну транзакцию. Тест ротации вручную блокирует только пользователя и этот путь не покрывает.

- [P2] Согласуйте порядок блокировок сброса MFA и обработки ссылки — <snapshot>\app\cli.py:172-172
  `reset_mfa_all()` удерживает строки пользователей, а позднее `issue_token()` обновляет их неизрасходованные токены. Параллельный `access_submit()` делает наоборот: блокирует токен в `inspect_token(..., lock=True)`, затем пользователя. При обработке ещё действующей ссылки во время сброса это даёт взаимную блокировку; если прервана CLI-транзакция, весь аварийный сброс откатится, в том числе уже напечатанные ссылки окажутся недействительны. Для двух путей нужен единый порядок блокировок.

- [P2] Учитывайте истечение по бездействию при очистке секрета — <snapshot>\app\cli.py:154-158
  Ротация считает сессию истёкшей только по `expires_at`, тогда как `load_session()` проверяет также `last_seen_at + policy.idle`. После начатой перепривязки в активной сессии пользователь может закрыть браузер: через 30 минут сессия уже непригодна, но до абсолютного срока CLI продолжает расшифровывать и перешифровывать её незавершённый секрет вместо удаления. Используйте те же условия истечения, что и при входе. Сам аварийный сброс из P1 №6 очищает секреты независимо от этих сроков. [SECURITY_BASELINE.md:137](docs/SECURITY_BASELINE.md#L137)

- [P2] Проверяйте принятие книги ровно на границе 200 000 строк — <snapshot>\tests\unit\test_files.py:157-159
  `test_200000_rows_pass` создаёт пять строк. Вместе с тестом отказа для 200 001 строки он останется зелёным, даже если валидатор ошибочно начнёт отклонять книгу ровно на разрешённой границе. Передайте заявленные 200 000 строк в положительном случае. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P2] Дождитесь обоих подтверждений у блокировки вместо sleep — <snapshot>\tests\integration\test_wp2_verify.py:157-159
  `results == []` после 0,8 секунды не означает, что оба POST уже прочитали старую сессию. При медленном запуске одного потока первый запрос успеет сменить токен до проверки CSRF вторым: тот законно вернёт 403, и тест упадёт вместо проверки гонки внутри `enroll_submit()`. Синхронизируйте оба запроса в точке после загрузки контекста и до захвата строки пользователя. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P3] Используйте заведомо неверный код в тесте блокировки — <snapshot>\tests\integration\test_wp2_verify.py:90-90
  `000000` — допустимый шестизначный TOTP и для случайного секрета может совпасть с кодом в одном из трёх принимаемых временных шагов. Тогда тест вместо первой ожидаемой неудачи успешно завершит подключение. Используйте значение, которое проходит модель формы, но гарантированно не является TOTP, либо фиксированные независимые секрет и время.

<details><summary>Состав снимка</summary>

- `.claude/commands/review-codex.md`
- `.claude/review-prompts/codex-gate-review.md`
- `.claude/review-prompts/codex-verify-review.md`
- `.claude/settings.json`
- `.dockerignore`
- `.env.example`
- `.gitattributes`
- `.github/workflows/ci.yml`
- `.gitignore`
- `.pre-commit-config.yaml`
- `AGENTS.md`
- `app/__init__.py`
- `app/catalog/__init__.py`
- `app/cli.py`
- `app/core/__init__.py`
- `app/core/audit/__init__.py`
- `app/core/audit/journal.py`
- `app/core/audit/models.py`
- `app/core/auth/__init__.py`
- `app/core/auth/deps.py`
- `app/core/auth/models.py`
- `app/core/auth/permissions.py`
- `app/core/auth/service.py`
- `app/core/config.py`
- `app/core/db.py`
- `app/core/errors.py`
- `app/core/files.py`
- `app/core/i18n/__init__.py`
- `app/core/i18n/en.json`
- `app/core/i18n/ru.json`
- `app/core/jobs/__init__.py`
- `app/core/jobs/models.py`
- `app/core/jobs/runner.py`
- `app/core/language.py`
- `app/core/logging.py`
- `app/core/middleware.py`
- `app/core/modules.py`
- `app/core/security/common-passwords.txt`
- `app/core/security/passwords.py`
- `app/core/security/tokens.py`
- `app/core/security/totp.py`
- `app/core/settings_store.py`
- `app/core/types.py`
- `app/core/web/__init__.py`
- `app/core/web/account_routes.py`
- `app/core/web/admin_routes.py`
- `app/core/web/auth_routes.py`
- `app/core/web/forms.py`
- `app/core/web/pages.py`
- `app/core/web/routes.py`
- `app/core/web/static/css/app.css`
- `app/core/web/static/css/tokens.css`
- `app/core/web/static/js/app.js`
- `app/core/web/static/js/theme-init.js`
- `app/core/web/static/vendor/bootstrap/css/bootstrap.min.css`
- `app/core/web/static/vendor/bootstrap/js/bootstrap.bundle.min.js`
- `app/core/web/static/vendor/bootstrap/LICENSE`
- `app/core/web/templates/_forms.html`
- `app/core/web/templates/access.html`
- `app/core/web/templates/account.html`
- `app/core/web/templates/admin_audit.html`
- `app/core/web/templates/admin_errors.html`
- `app/core/web/templates/admin_link.html`
- `app/core/web/templates/admin_settings.html`
- `app/core/web/templates/admin_user.html`
- `app/core/web/templates/admin_user_new.html`
- `app/core/web/templates/admin_users.html`
- `app/core/web/templates/base.html`
- `app/core/web/templates/enroll.html`
- `app/core/web/templates/error.html`
- `app/core/web/templates/home.html`
- `app/core/web/templates/login.html`
- `app/core/web/templates/login_mfa.html`
- `app/core/web/templates/recovery_codes.html`
- `app/integrations/__init__.py`
- `app/integrations/erply/__init__.py`
- `app/main.py`
- `app/modules/__init__.py`
- `app/modules/logistics_audit/__init__.py`
- `app/modules/supply_planner/__init__.py`
- `app/modules/supply_planner/domain/__init__.py`
- `app/modules/supply_planner/services/__init__.py`
- `app/worker.py`
- `CLAUDE.md`
- `compose.yml`
- `deploy/dev/initdb/01-test-database.sql`
- `deploy/dev/initdb/02-app-login.sh`
- `Dockerfile`
- `docs/ACCEPTANCE_V1.md`
- `docs/AI_DEVELOPMENT_WORKFLOW.md`
- `docs/AI_PROJECT_BRIEF.md`
- `docs/ARCHITECTURE.md`
- `docs/audit/LOGISTICS_AUDITOR_AUDIT.md`
- `docs/DECISIONS.md`
- `docs/discovery/ERPLY_DISCOVERY.md`
- `docs/HANDOFF.md`
- `docs/OPEN_QUESTIONS_TRIAGE.md`
- `docs/OUT_OF_SCOPE.md`
- `docs/PROJECT_CONTEXT.md`
- `docs/reviews/2026-11-22-drafts-review-1.md`
- `docs/reviews/2026-11-22-drafts-review-2.md`
- `docs/reviews/2026-11-24-gate0-main.md`
- `docs/reviews/2026-11-24-gate0-verify-1.md`
- `docs/reviews/2026-11-24-gate0-verify-2.md`
- `docs/reviews/2026-11-24-gate0-verify-2-request.md`
- `docs/reviews/2026-11-24-gate0-verify-3-request.md`
- `docs/reviews/2026-11-25-gate0-verify-3.md`
- `docs/reviews/2026-11-25-gate0-verify-4.md`
- `docs/reviews/2026-11-25-gate0-verify-4-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-2.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-2-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-3.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-3-request.md`
- `docs/reviews/2026-11-25-wp1-skeleton-verify-request.md`
- `docs/reviews/2026-11-25-wp2-security.md`
- `docs/reviews/2026-11-25-wp2-security-request.md`
- `docs/reviews/2026-11-25-wp2-security-verify.md`
- `docs/reviews/2026-11-25-wp2-security-verify-2-request.md`
- `docs/reviews/2026-11-25-wp2-security-verify-request.md`
- `docs/reviews/README.md`
- `docs/SCOPE_V1.md`
- `docs/SECURITY_BASELINE.md`
- `docs/THIRD_PARTY.md`
- `docs/WORK_PLAN.md`
- `migrations/__init__.py`
- `migrations/env.py`
- `migrations/script.py.mako`
- `migrations/versions/0001_core_baseline.py`
- `migrations/versions/0002_core_security.py`
- `pyproject.toml`
- `README.md`
- `requirements.lock`
- `requirements-dev.lock`
- `scripts/discovery/erply_discovery.py`
- `tests/__init__.py`
- `tests/conftest.py`
- `tests/integration/__init__.py`
- `tests/integration/conftest.py`
- `tests/integration/test_account.py`
- `tests/integration/test_auth_flows.py`
- `tests/integration/test_cli.py`
- `tests/integration/test_jobs.py`
- `tests/integration/test_journal.py`
- `tests/integration/test_migrations.py`
- `tests/integration/test_settings_errors.py`
- `tests/integration/test_web_security.py`
- `tests/integration/test_wp2_hardening.py`
- `tests/integration/test_wp2_verify.py`
- `tests/js/app_harness.js`
- `tests/unit/__init__.py`
- `tests/unit/test_deploy_config.py`
- `tests/unit/test_files.py`
- `tests/unit/test_i18n_errors_config.py`
- `tests/unit/test_logging.py`
- `tests/unit/test_process_errors.py`
- `tests/unit/test_third_party.py`
- `tests/unit/test_types.py`
- `tests/unit/test_web_script.py`
- `tests/unit/test_web_shell.py`
- `tools/check.ps1`
- `tools/codex_review.ps1`

</details>