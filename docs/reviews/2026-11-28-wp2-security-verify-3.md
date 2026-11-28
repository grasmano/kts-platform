# Ревью Codex: wp2-security-verify-3

| Поле | Значение |
|---|---|
| Дата | 2026-11-28 14:28 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-28-wp2-security-verify-3-request.md` |
| База | 9ffbe4f (9ffbe4f) |
| Файлов в снимке | 165; изменений относительно базы: 89 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 28%] ........................................................................ [ 56%] ........................................................................ [ 85%] .....................................                                    [100%] 253 passed in 235.51s (0:03:55) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

По нумерации фокуса RESOLVED: P1 №4 (2 × 100 001 = 200 002, повторная цель отклоняется) и №6; P2 №1, №3, №4 и №5. PARTIALLY RESOLVED: P1 №1, №2, №3 и №5; P2 №2; P3 №1. Указанные 253 теста повторно не запускались; оставшиеся P1 блокируют WP2.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Не удаляйте cookie при отказе по устаревшей сессии — <snapshot>\app\main.py:90-92
  P1 №1 — PARTIALLY RESOLVED. `stale_session()` больше не меняет cookie, но если второй POST от браузера дойдёт до `csrf_session()` или `_context()` уже после ротации токена первым запросом, он получит `NotAuthenticated` без `step`. Для `Accept: text/html` обработчик ниже отправит удаление cookie: поздний ответ снова сотрёт токен победителя. Не удаляйте cookie из ответа на нераспознанный токен; проверьте также этот порядок запросов, поскольку нынешний барьер принудительно загружает обе сессии до ротации. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P1] Отклоняйте неоднозначные объявления книги в манифесте — <snapshot>\app\core\files.py:109-114
  P1 №3 — PARTIALLY RESOLVED. Для обычного `Override` проверка верна, но она читает `PartName` и `ContentType` только из атрибутов. В закреплённом openpyxl 3.1.5 `Override.from_tree()` наследует `Serialisable.from_tree()`: одноимённый дочерний элемент также задаёт свойство и может заменить значение атрибута. Поэтому валидатор и `_find_workbook_part()` всё ещё могут выбрать разные книги. Отклоняйте неканоническую структуру `Override` до сравнения путей и закрепите это тестом. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Отличайте отсутствующий номер строки от нестандартной записи — <snapshot>\app\core\files.py:193-195
  P1 №5 — PARTIALLY RESOLVED. `_count_rows()` трактует любое `r`, не прошедшее `isdigit()`, как отсутствие номера. `WorkSheetParser.parse_row()` в openpyxl 3.1.5, напротив, принимает целое число с пробелами или знаком, а также целочисленное значение в десятичной записи. Для одной такой строки с номером 200 001 без `dimension` валидатор насчитает 1, а импортёр пройдёт 200 001 строку. Используйте неявную нумерацию только при отсутствии атрибута; неподдерживаемую запись безопаснее отклонить. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Сохраните лимит на число физических строк листа — <snapshot>\app\core\files.py:192-195
  Исправление для разреженных листов заменило счётчик элементов `row` максимальным индексом. Если номера повторяются или убывают, лист может содержать больше 200 000 элементов `row` и пройти проверку: даже если `iter_rows()` не выдаст повторную позицию, парсер всё равно разбирает эти элементы. Считайте физические строки наряду с диапазоном либо отклоняйте немонотонную нумерацию. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P1] Ограничьте стоимость разбора диапазона листа — <snapshot>\app\core\files.py:196-199
  Новый `DIMENSION_LAST_ROW.search()` имеет квадратичное время на длинном некорректном `dimension.ref`: незафиксированное в начале выражение повторно перебирает буквенный префикс с каждой позиции, когда подходящего окончания нет. Допустимый размер архива не защищает обработчик от длительной загрузки CPU уже на этапе проверки. Ограничьте длину координаты до разбора и отклоняйте некорректный диапазон за линейное время. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P1] Проверяйте точное ZIP-имя абсолютной цели листа — <snapshot>\app\core\files.py:140-142
  Даже при согласованном имени книги `_relationships()` применяет `normpath()` к абсолютной цели листа, тогда как `openpyxl.packaging.relationship.get_dependents()` в версии 3.1.5 лишь удаляет первый `/`. ZIP различает буквальное и нормализованное имена. Если обе записи существуют вне `xl/worksheets/`, проверка посчитает строки одной, а импортёр откроет другую. Отклоняйте неканонические абсолютные цели, а не перенаправляйте проверку на соседнюю запись. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Журналируйте сброс MFA в транзакции каждого пользователя — <snapshot>\app\cli.py:233-237
  После перехода на отдельные коммиты `core.mfa_reset_all` записывается лишь в конце команды. Если процесс остановится между пользователями, часть факторов и сессий уже отозвана, а события сброса нет. Для деактивированной записи не будет даже косвенного события выпуска ссылки. Фиксируйте сброс конкретной учётной записи в той же транзакции, что и отзыв; итоговая запись может остаться сводной. [SECURITY_BASELINE.md:63–67](docs/SECURITY_BASELINE.md#L63-L67)

- [P1] Проверьте оба счётчика после успешного переподтверждения — <snapshot>\tests\integration\test_wp2_verify.py:353-359
  P1 №2 — PARTIALLY RESOLVED по тестам: код разделяет счётчики правильно, но новый тест проверяет только `failed_attempts` после подключения TOTP. Он останется зелёным, если `register_success()` начнёт обнулять историю D-54 или если убрать его вызов из `change_password()` либо `second_factor_confirmed()`. Зафиксируйте для этих изменённых путей результат серии «ошибки → успех»: счётчик блокировки равен нулю, число неудач с прошлого входа сохранено. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P2] Согласуйте порядок блокировок CLI и административного сброса — <snapshot>\app\core\web\admin_routes.py:269-270
  P2 №2 — PARTIALLY RESOLVED. Для уже выданной ссылки порядок согласован с `access_submit()`, но `admin_routes.mfa_reset()` сначала вызывает `clear_second_factor()` и отзывает сессии, а затем обновляет токены в `issue_token()`. При одновременном сбросе пользователя с действующим фактором и неизрасходованной ссылкой веб-запрос может удерживать строку пользователя, а CLI — строку токена; PostgreSQL прервёт одну транзакцию. Используйте единый порядок и для административного POST.

- [P3] Замените оставшийся случайно допустимый отрицательный TOTP — <snapshot>\tests\integration\test_account.py:87-87
  P3 №1 — PARTIALLY RESOLVED. В тесте перепривязки осталось `123456`. После входа следующий шаг окна TOTP ещё не использован: если его код совпадёт с этой строкой, запрос вернёт 303 вместо ожидаемого 401. Используйте здесь тот же заведомо неверный `abcdef`, который проходит валидацию формы.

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
- `docs/reviews/2026-11-28-wp2-security-verify-2.md`
- `docs/reviews/2026-11-28-wp2-security-verify-3-request.md`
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