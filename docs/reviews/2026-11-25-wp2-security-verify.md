# Ревью Codex: wp2-security-verify

| Поле | Значение |
|---|---|
| Дата | 2026-11-25 22:37 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-11-25-wp2-security-verify-request.md` |
| База | HEAD (9ffbe4f) |
| Файлов в снимке | 159; изменений относительно базы: 82 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 32%] ........................................................................ [ 65%] ........................................................................ [ 98%] ....                                                                     [100%] 220 passed in 104.44s (0:01:44) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

По исходным находкам: RESOLVED — №1, 2, 4, 7, 10, 12–20, 23–29; PARTIALLY RESOLVED — №3, 5, 6, 8, 9, 11, 21, 22; NOT RESOLVED — нет. Пример №18 подтверждается: 26.11.2026 00:30 в Таллинне соответствует 25.11.2026 22:30 UTC; заявленные 220 тестов повторно не запускались. Оставшиеся и новые [P1] блокируют gate.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Применяйте квоту и блокировку при подтверждении нового TOTP — <snapshot>\app\core\web\auth_routes.py:368-372
  №5–6 — PARTIALLY RESOLVED. Вход и переподтверждение защищены, но `enroll_submit` сразу вызывает `confirm_enrollment`: попытка не занимает IP-квоту, неверный код только журналируется, а `locked_until` не проверяется. Если учётную запись заблокировали после открытия формы подключения, правильный код всё ещё завершает вход. Примените те же проверки до сверки кода и проверьте этот сценарий через HTTP. [SECURITY_BASELINE.md:70–72](docs/SECURITY_BASELINE.md#L70-L72)

- [P1] Погашайте подключаемый TOTP в самой сессии атомарно — <snapshot>\app\core\auth\service.py:473-476
  №3 — PARTIALLY RESOLVED. Для входа блокировка пользователя и условный `UPDATE` резервного кода работают. Но при подключении два POST могут заранее загрузить одну `auth.session`: второй дождётся блокировки пользователя, однако прочитает прежний `pending_totp_enc` из ORM-сессии. `confirm_enrollment` проверяет его без `last_step`, поэтому оба запроса получат успех, а второй заменит только что показанные первому резервные коды. Нужна повторная проверка актуального состояния строки сессии под блокировкой. [ACCEPTANCE_V1.md:29](docs/ACCEPTANCE_V1.md#L29)

- [P1] Используйте для квоты IP только от доверенного прокси — <snapshot>\app\core\auth\deps.py:105-106
  Для №5 атомарности в PostgreSQL недостаточно: `client_ip()` берёт `request.client.host`, а команда запуска в `Dockerfile:23` доверяет forwarded-заголовкам от любого отправителя. В поставляемом Compose порт web доступен напрямую, без Caddy, поэтому ключ квоты и IP в журнале могут определяться клиентом, а не сетевым соединением. Отключите доверие к таким заголовкам при прямом доступе и ограничьте его адресом прокси при проксировании. [SECURITY_BASELINE.md:70–72](docs/SECURITY_BASELINE.md#L70-L72)

- [P1] Не требуйте поле CSRF при действительном токене в заголовке — <snapshot>\app\core\web\forms.py:14-16
  Новая регрессия исправления №14: `csrf_session` принимает `X-CSRF-Token`, но затем каждая модель формы требует ещё и поле `csrf_token`. Клиент с действующей сессией, своим Origin и правильным токеном только в заголовке получит 422 вместо выполнения операции. Оставьте проверку обязательного токена в CSRF-зависимости и проверьте оба разрешённых способа передачи. [SECURITY_BASELINE.md:248–252](docs/SECURITY_BASELINE.md#L248-L252)

- [P1] Завершайте вход по резервному коду с обычным сроком сессии — <snapshot>\app\core\web\auth_routes.py:385-389
  Новая регрессия №7: после резервного кода `complete_login(..., state=ENROLLMENT)` выставляет `mfa_at`, но оставляет десятиминутный срок предварительной сессии. При подтверждении нового TOTP эта ветка выбирает `extend=False`. В результате полноценная сессия истекает через остаток тех же десяти минут, даже если пользователь активен. Сохранять прежний срок нужно при смене фактора внутри уже активной сессии, а не при первом переходе в `ACTIVE`. [SECURITY_BASELINE.md:136–139](docs/SECURITY_BASELINE.md#L136-L139)

- [P1] Удаляйте незавершённые секреты при аварийном сбросе — <snapshot>\app\cli.py:156-160
  №8–9 — PARTIALLY RESOLVED. Подтверждённые факторы отключённых пользователей очищаются, и обычная ротация сохраняет открытое подключение. Но после потери ключа `reset-mfa --all` лишь отзывает enrollment-сессии, оставляя их `pending_totp_enc`. Следующий `rotate-totp-key` выбирает и эти отозванные строки; расшифровать их уже нечем, поэтому вся ротация откатывается. Очистите pending-секреты при аварийном сбросе и проверьте последовательность «открытое подключение → потеря ключа → сброс → следующая ротация». [SECURITY_BASELINE.md:63–67](docs/SECURITY_BASELINE.md#L63-L67)

- [P1] Не перезаписывайте изменившийся секрет во время ротации — <snapshot>\app\cli.py:139-143
  `rotate_totp_key` читает секреты без блокировки и позднее записывает шифротекст по ID строки. При параллельной перепривязке CLI может записать прежний секрет поверх нового; для pending-секрета аналогичная гонка возвращает значение, уже погашенное при подтверждении. Перешифровывайте под блокировкой строки либо обновляйте условно, только если исходный шифротекст не изменился. [DECISIONS.md:566–568](docs/DECISIONS.md#L566-L568)

- [P1] Фиксируйте истечение ссылки без повторной отправки формы — <snapshot>\app\core\web\auth_routes.py:214-216
  №11 — PARTIALLY RESOLVED. POST по известному использованному или просроченному токену теперь учитывает неудачу правильного пользователя. Но при обычном открытии уже просроченной ссылки GET возвращает 404 без записи; `access.html` в этом состоянии не показывает форму, и POST не последует. В журнале остаётся только выпуск с плановым сроком, а не событие истечения. Тест покрывает искусственный POST, но не этот пользовательский сценарий. [SECURITY_BASELINE.md:114–119](docs/SECURITY_BASELINE.md#L114-L119)

- [P1] Считайте строки по связям книги, а не по каталогу ZIP — <snapshot>\app\core\files.py:102-106
  №21 — PARTIALLY RESOLVED. Число объявленных листов ограничено, но `_sheet_parts` выбирает XML для подсчёта строк по префиксу имени, независимо от связей `workbook.xml.rels`. Если действительный лист расположен по другой внутренней цели связи, его строки вообще не попадут в `_count_rows`: книга с одним листом и 200 001 строкой пройдёт проверку. Разрешайте внутренние связи объявленных листов и проверяйте именно те части, которые затем прочитает импортёр. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Проверяйте POST-матрицу также для роли аудитора — <snapshot>\tests\integration\test_wp2_hardening.py:452-456
  №22 — PARTIALLY RESOLVED. Все перечисленные POST проверяются только от `supply_planner.approver`, у которого нет ни одного права `core.*`. Если маршрут назначения ролей ошибочно потребует `core.audit_log` вместо `core.users`, этот тест по-прежнему пройдёт, хотя аудитор сможет менять роли. Добавьте в матрицу аудитора: выгрузка журнала ему разрешена, изменение пользователей и настроек — нет; для отказов проверяйте отсутствие соответствующего изменения. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P1] Проверяйте, что перечислитель действительно обошёл маршруты — <snapshot>\tests\integration\test_web_security.py:41-44
  `app_routes()` выбирает только непосредственные `APIRoute` из `app.routes`, тогда как прикладные маршруты зарегистрированы через `include_router`, а закреплённый FastAPI использует обёртки включённых роутеров. Пустой список делает зелёными сразу три теста: объявление прав, CSRF и отказ анонимному пользователю. Обходите эффективные маршруты и независимо проверяйте наличие хотя бы известных `POST /login` и `POST /admin/users/{user_id}/roles` до проверки их зависимостей. [SECURITY_BASELINE.md:155–157](docs/SECURITY_BASELINE.md#L155-L157)

- [P1] Передавайте пароль новой роли как SQL-литерал безопасно — <snapshot>\deploy\dev\initdb\02-app-login.sh:11-12
  Логин из №1 действительно непривилегирован, но init-скрипт подставляет пароль из окружения прямо в SQL, выполняемый владельцем кластера. Обычного апострофа в пароле достаточно, чтобы инициализация не завершилась; та же подстановка повторена в `tests/conftest.py:85`. Используйте механизм безопасного формирования PostgreSQL-литерала в обоих местах, без вывода пароля при ошибке. [SECURITY_BASELINE.md:306–307](docs/SECURITY_BASELINE.md#L306-L307)

- [P2] Не занимайте второе соединение для квоты при удержании первого — <snapshot>\app\core\web\auth_routes.py:51-54
  В `mfa_submit` и `reconfirm_user` зависимость авторизации уже прочитала сессию из БД и удерживает соединение до завершения запроса. Затем `reserve_ip_attempt` запрашивает второе соединение из того же ограниченного пула. Если все соединения заняты запросами на этой стадии, ни один из них не сможет освободить первое до тайм-аута второго. Тест параллельной квоты вызывает сервис без внешней транзакции и этого не выявляет. Резервируйте квоту до захвата соединения авторизации либо из отдельно ограниченного пула.

- [P2] Не обновляйте языковой кэш синхронно в цикле событий — <snapshot>\app\core\language.py:34-38
  Исправление №19 добавило синхронный запрос к БД при истечении кэша. `request_language()` вызывается также из асинхронных обработчиков ошибок, в том числе для обычного 404. При медленном соединении или занятом пуле такой запрос задержит весь цикл событий, включая health-проверки. Разделите чтение готового значения и обновление кэша вне цикла событий.

- [P2] Возвращайте ошибку файла для неподдерживаемой кодировки XML — <snapshot>\app\core\files.py:79-84
  Новый разбор XML обрабатывает `ParseError` и `DefusedXmlException`, но неизвестная кодировка из XML-декларации может вызвать `LookupError`. Тогда вместо штатного отказа `NOT_A_WORKBOOK` из проверки загрузки выходит необработанное исключение. Это относится и к потоковому разбору листа в `_count_rows`; тесты UTF‑8 и UTF‑16 проверяют только поддержанные кодировки. [AGENTS.md:57–58](AGENTS.md#L57-L58)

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
- `tests/js/app_harness.js`
- `tests/unit/__init__.py`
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