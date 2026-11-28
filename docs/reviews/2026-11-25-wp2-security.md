# Ревью Codex: wp2-security

| Поле | Значение |
|---|---|
| Дата | 2026-11-25 20:04 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | CLI в режиме exec review не выводит |
| Режим | `codex exec review`, read-only, без пользовательского конфига, очищенный снимок |
| Промпт | `.claude/review-prompts/codex-gate-review.md` |
| Фокус | `docs/reviews/2026-11-25-wp2-security-request.md` |
| База | HEAD (9ffbe4f) |
| Файлов в снимке | 153; изменений относительно базы: 75 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 38%] ........................................................................ [ 77%] .........................................                                [100%] 185 passed in 71.07s (0:01:11) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

WP2 нельзя принять: одноразовость факторов и ссылок не гарантирована при параллельных запросах, часть проверок не соблюдает блокировку, а приложение получает привилегированные учётные данные БД. Перед повторным ревью нужны исправления и проверки с независимыми транзакциями и реальным ограниченным логином БД.
VERDICT: CHANGES REQUESTED

Full review comments:

- [P1] Подключайте web и worker к БД непривилегированным логином — <snapshot>/app/core/db.py:54-59
  В поставляемом Compose логин `kts` одновременно указан как `POSTGRES_USER` и как пользователь БД для web и worker. Параметр `role=kts_app` меняет текущую роль, но не лишает соединение полномочий исходного суперпользователя. Поэтому проверка `current_user` и запрета прямого DELETE в `test_journal.py` проходит, хотя журнал не защищён от приложения на уровне учётных данных. Разделите логины миграций и приложения и проверяйте права реального login-role. [SECURITY_BASELINE.md:289–296](docs/SECURITY_BASELINE.md#L289-L296)

- [P1] Погашайте одноразовую ссылку атомарно — <snapshot>/app/core/auth/service.py:203-204
  `find_token()` проверяет `used_at` без блокировки, а `consume_token()` затем безусловно присваивает время. Два параллельных POST могут оба увидеть действующий токен и оба сменить пароль по одной ссылке; итоговый пароль определит последняя транзакция. Проверка срока, погашение и защищаемое действие должны допускать ровно одного победителя. [DECISIONS.md:571–576](docs/DECISIONS.md#L571-L576)

- [P1] Сериализуйте проверку и расходование второго фактора — <snapshot>/app/core/auth/service.py:355-359
  `verify_totp()` проверяет шаг по ранее прочитанному `User`, а `use_recovery_code()` аналогично читает неиспользованный код перед записью `used_at`. При двух ожидающих MFA-сессиях параллельные транзакции могут обе принять один и тот же фактор. Нужна атомарная смена состояния в БД и тест с независимыми транзакциями: существующие тесты проверяют только последовательный повтор. [ACCEPTANCE_V1.md:29](docs/ACCEPTANCE_V1.md#L29)

- [P1] Не теряйте неудачные попытки при параллельных входах — <snapshot>/app/core/auth/service.py:233-237
  `failed_attempts += 1` и `failures_since_login += 1` работают с копией строки в ORM. Если несколько проверок пароля прочитали прежнее значение до первого коммита, они запишут одинаковый результат. Пять отказов тогда не обязательно блокируют учётную запись, а число неудач на следующем входе занижено. Инкремент и установку блокировки следует выполнять одной сериализованной операцией. [SECURITY_BASELINE.md:70–72](docs/SECURITY_BASELINE.md#L70-L72)

- [P1] Резервируйте попытку по IP до проверки реквизитов — <snapshot>/app/core/web/auth_routes.py:74-77
  `ip_rate_limited()` считает только видимые записи, а `record_attempt()` выполняется в транзакции, которая фиксируется после обработки запроса. На границе лимита несколько одновременных входов с одного IP получат разрешение. Кроме того, `mfa_submit()` вовсе не учитывает попытки по IP, поэтому общий предел не действует для проверки кодов. Используйте общую атомарную квоту на попытки аутентификации. [SECURITY_BASELINE.md:70–72](docs/SECURITY_BASELINE.md#L70-L72)

- [P1] Учитывайте блокировку при восстановлении и переподтверждении — <snapshot>/app/core/web/auth_routes.py:218-221
  В ветке `MFA_ENROLLMENT` неверный пароль вызывает `register_failure()`, но `is_locked()` не проверяется: даже после пятого отказа та же форма продолжает проверять пароли и принимает верный. Та же проблема есть в `change_password()` и `second_factor_confirmed()` у уже открытой сессии. Проверка блокировки должна предшествовать проверке реквизитов и в этих сценариях. [SECURITY_BASELINE.md:70–76](docs/SECURITY_BASELINE.md#L70-L76)

- [P1] Меняйте токен текущей сессии при смене пароля — <snapshot>/app/core/web/account_routes.py:63-65
  `change_password()` отзывает остальные сессии, но сохраняет и строку, и токен текущей. Копия этой cookie остаётся действительной после смены пароля, поскольку сервер не может отличить её от текущего браузера. Выдайте браузеру новый токен без продления абсолютного срока и проверьте, что прежняя cookie больше не принимается. [SECURITY_BASELINE.md:136–139](docs/SECURITY_BASELINE.md#L136-L139)

- [P1] Сбрасывайте факторы и у деактивированных пользователей — <snapshot>/app/cli.py:150-153
  `reset-mfa --all` выбирает только активных пользователей. После аварийного сброса у отключённого пользователя остаются старый зашифрованный секрет и резервные коды. При повторной активации фактор либо по-прежнему действителен, либо не расшифровывается после утраты ключа; `verify-mfa-secrets` также продолжит находить этот секрет. Аннулирование должно охватывать все учётные записи независимо от того, кому сейчас можно выдавать ссылку. [SECURITY_BASELINE.md:63–67](docs/SECURITY_BASELINE.md#L63-L67)

- [P1] Не обрывайте первичное подключение TOTP при ротации ключа — <snapshot>/app/cli.py:134-138
  Если пользователь уже обменял ссылку на enrollment-сессию, `rotate-totp-key` стирает её единственный pending-секрет. `enroll_page()` после этого перенаправляет на `/account`, а `/account` возвращает незавершённую сессию на enrolment. Начать заново по уже погашенной ссылке нельзя. Перешифровывайте действующий pending-секрет вместе с основным либо предоставьте безопасное возобновление в той же сессии. [SECURITY_BASELINE.md:195–196](docs/SECURITY_BASELINE.md#L195-L196)

- [P1] Не сохраняйте отображаемое имя в журнале и его выгрузке — <snapshot>/app/core/web/admin_routes.py:175-178
  `before` и `after` включают `display_name` целиком, даже если администратор меняет только флаг активности. `filter_details()` пропускает это вложенное значение, так что имя сотрудника оказывается в неизменяемом журнале и в XLSX, доступном роли `core.auditor`. Для имени достаточно факта изменения; требуемый снимок логина актёра уже хранится отдельно. [SECURITY_BASELINE.md:14](docs/SECURITY_BASELINE.md#L14)

- [P1] Регистрируйте истечение известных токенов отдельно — <snapshot>/app/core/auth/service.py:194-196
  `find_token()` возвращает одинаковый `None` для неизвестного, использованного и просроченного токена. В результате событие истечения не создаётся, а POST по известной просроченной ссылке пишет анонимное `invalid_or_expired`, не учитывая неудачу для соответствующей учётной записи. Внешний ответ можно оставить одинаковым; внутри нужно сохранить причину, учесть попытку и не писать сам токен. [SECURITY_BASELINE.md:114–119](docs/SECURITY_BASELINE.md#L114-L119)

- [P1] Журналируйте неудачи при подключении второго фактора — <snapshot>/app/core/web/auth_routes.py:294-297
  При неверном коде `enroll_submit()` просто повторно показывает форму; при неверном пароле по ссылке MFA `access_submit()` увеличивает счётчик, но обычная неудача также не попадает в журнал. По журналу нельзя восстановить обязательные неудачные шаги восстановления. Записывайте событие с причиной и идентификатором пользователя, не сохраняя пароль, токен или код. [SECURITY_BASELINE.md:114–119](docs/SECURITY_BASELINE.md#L114-L119)

- [P1] Записывайте отказ в сбросе собственной 2FA — <snapshot>/app/core/web/admin_routes.py:249-251
  Запрет самосброса возвращает 403 непосредственно из `mfa_reset()`, минуя `auth.access_denied` в зависимости авторизации. Поэтому попытка администратора сбросить свою 2FA правильно отклонена, но обязательной записи об отказе нет. Проверьте в тесте самосброса и HTTP-ответ, и событие журнала. [SECURITY_BASELINE.md:365](docs/SECURITY_BASELINE.md#L365)

- [P1] Отклоняйте неописанные поля форм на сервере — <snapshot>/app/core/web/admin_routes.py:76-78
  Отдельные параметры `Form(...)` ограничивают известные значения, но FastAPI игнорирует лишние поля. Например, запрос создания пользователя с корректными данными и неизвестным полем будет принят и создаст запись. Это не выполняет CORE-09: неизвестный ввод должен вызвать ошибку до изменения БД. Примените модели с запретом дополнительных полей к формам и учтите в них штатный CSRF-токен. [SECURITY_BASELINE.md:241–246](docs/SECURITY_BASELINE.md#L241-L246)

- [P1] Не создавайте пользователя при неизвестной роли — <snapshot>/app/core/auth/service.py:131-136
  `create_user()` уже выполнил `db.flush()` для пользователя, когда обнаруживает неизвестную роль и выбрасывает `ValueError`. Маршрут ловит исключение и нормально возвращает 422, поэтому `session_scope()` фиксирует вставку. В результате логин занят, хотя ни событие создания, ни ссылка подключения не созданы. Проверяйте роли до вставки либо откатывайте операцию целиком.

- [P1] Фиксируйте транзакцию до отправки успешного HTTP-ответа — <snapshot>/app/core/auth/deps.py:104-108
  `get_db` — yield-зависимость с областью `request` по умолчанию, а коммит выполняется после `yield` в `session_scope()`. В этой версии FastAPI завершение такой зависимости происходит после отправки ответа. Поэтому при ошибке финальной записи клиент уже может получить подтверждение смены пароля, новую cookie или резервные коды, которых в БД нет. Завершайте транзакцию до отправки ответа, в том числе при ошибке коммита.

- [P1] Добавьте фильтр журнала по действию — <snapshot>/app/core/web/admin_routes.py:317-322
  `audit_query()` принимает пользователя, модуль, результат и период, но не `action`. Аудитор не может выбрать, например, только `users.roles_changed` ни на экране, ни в выгрузке, хотя фильтр по действию явно обязателен. Передавайте один и тот же валидированный фильтр в просмотр, пагинацию и экспорт. [SECURITY_BASELINE.md:368–369](docs/SECURITY_BASELINE.md#L368-L369)

- [P1] Фильтруйте журнал по тому же часовому поясу, что и на экране — <snapshot>/app/core/web/admin_routes.py:330-335
  В таблице `dt` показывает время Europe/Tallinn, а `audit_query()` строит обе границы суток в UTC. Например, запись за 26 ноября 00:30 по Таллину видна в таблице как 26 ноября, но исчезает из просмотра и выгрузки за этот день. Вычисляйте начало и конец местных суток, а затем переводите их в UTC. [ARCHITECTURE.md:150](docs/ARCHITECTURE.md#L150)

- [P1] Применяйте сохранённый язык по умолчанию — <snapshot>/app/core/settings_store.py:30-35
  После изменения `core.default_language` на `en` админка показывает новую версию, но `request_language()` продолжает брать значение из `app.state.default_language`, установленного из окружения при старте. Пользователь без языковой cookie и подходящего `Accept-Language` по-прежнему получает прежний язык, даже после перезапуска. Тест P02 проверяет историю записей, но не действие настройки. [SCOPE_V1.md:46](docs/SCOPE_V1.md#L46)

- [P1] Проверяйте декларации макросов целиком — <snapshot>/app/core/files.py:52-55
  `check_xlsx_upload()` проверяет только первый мегабайт `[Content_Types].xml` и ищет маркер как необработанные байты. Это не гарантирует обнаружение макросного типа во всём XML-документе с учётом его кодировки. Безопасно разбирайте весь манифест в установленном бюджете либо отклоняйте манифест, который нельзя проверить полностью. [SECURITY_BASELINE.md:270–273](docs/SECURITY_BASELINE.md#L270-L273)

- [P1] Проверяйте лимиты листов и строк в книге — <snapshot>/app/core/files.py:47-50
  Количество ZIP-записей и их объём не ограничивают число листов и строк. Например, обычная небольшая книга с 21 пустым листом проходит `check_xlsx_upload()` без ошибки. Добавьте проверку структуры книги и ограниченный подсчёт строк, чтобы успешная проверка соответствовала лимитам 20 листов и 200 000 строк. [SECURITY_BASELINE.md:270–271](docs/SECURITY_BASELINE.md#L270-L271)

- [P1] Проверьте права на изменяющие маршруты в матрице S06 — <snapshot>/tests/integration/test_web_security.py:91-97
  `ADMIN_PAGES` охватывает только пять GET-страниц. Если зависимость на POST смены ролей или сброса MFA будет ослаблена до `LoggedIn`, перечислитель по-прежнему увидит непубличный маршрут, а матрица не заметит, что действие разрешено обычному пользователю. Проверяйте ожидаемое право независимо от объявления маршрута, включая POST с корректным CSRF и отсутствием изменений после отказа. [AGENTS.md:57–58](AGENTS.md#L57-L58)

- [P2] Используйте согласованный CSRF-токен на публичной форме — <snapshot>/app/core/auth/deps.py:207-213
  `login_page()` и `access_page()` всегда выводят prelogin-токен, а `_expected_csrf()` при наличии любой живой сессии ожидает токен этой сессии. Если открыть ссылку подключения в браузере с активной или незавершённой сессией, форма отображается нормально, но её штатная отправка завершается 403. Выбор источника токена при рендеринге и проверке должен совпадать без ослабления проверки Origin.

- [P2] Не используйте отсоединённые ORM-объекты на странице ошибки — <snapshot>/app/core/web/pages.py:73-78
  При отказе в доступе `_context()` уже поместил `AuthContext` в `request.state`, затем `Forbidden` приводит к rollback и закрытию DB-сессии. Для запроса с `Accept: text/html` обработчик ошибки снова читает `auth.session.csrf_token` и другие истёкшие после rollback атрибуты. Вместо штатной страницы 403 браузер может получить ошибку `DetachedInstanceError`; JSON-проверки этого не обнаруживают. Передавайте шаблону обычные значения или рендерите ошибку без ORM-контекста.

- [P2] Не блокируйте цикл событий синхронной проверкой CSRF в БД — <snapshot>/app/core/auth/deps.py:199-201
  `csrf_protect()` — асинхронная зависимость, но `_expected_csrf()` открывает синхронное соединение SQLAlchemy прямо в потоке event loop. Если запрос в БД медленный или пул занят, один POST задерживает обработку остальных запросов, включая health. Выполняйте синхронную часть в рабочем потоке либо используйте асинхронный доступ к БД.

- [P2] Отклоняйте не-ASCII цифры TOTP как неверный код — <snapshot>/app/core/security/totp.py:75-76
  `str.isdigit()` допускает, например, арабские цифры, а `hmac.compare_digest()` для строк поддерживает только ASCII. При вводе шести таких цифр проверка выбрасывает `TypeError`, возвращая 500 вместо обычного отказа и пропуская учёт неудачи. Проверяйте именно шесть ASCII-цифр до сравнения.

- [P2] Не обрезайте выгрузку журнала без предупреждения — <snapshot>/app/core/web/admin_routes.py:390-394
  При 5001 совпадающей записи экспорт возвращает успешный XLSX на 5000 строк. Ни ответ, ни интерфейс не сообщают, что часть результатов отсутствует. Для аудиторской выборки это неотличимо от полного отчёта. Сохраните ограничение ресурсов, но обнаруживайте превышение и предлагайте сузить период либо выгружать данные частями.

- [P2] Проверяйте календарные даты до формирования выборки — <snapshot>/app/core/web/admin_routes.py:306-313
  Шаблон входа принимает календарно невозможные даты, после чего `parse_date()` молча отключает соответствующий фильтр. Кроме того, допустимая дата `9999-12-31` в `date_to` вызывает `OverflowError` при прибавлении суток. Для просмотра и экспорта возвращайте ошибку валидации, а не расширенную выборку или 500.

- [P2] Убедитесь, что тест выхода действительно повторно посылает cookie — <snapshot>/tests/integration/test_auth_flows.py:178-182
  Для одночастного хоста `https://testserver` cookie jar использует эффективный домен `testserver.local`. Cookie, установленная вручную с `domain="testserver"`, не подтверждает, что прежний токен дошёл до сервера. Поэтому редирект может означать просто анонимный запрос и тест останется зелёным даже без серверного отзыва. Проверьте, что тот же клиент с копией cookie имеет доступ до выхода и теряет его после. [ACCEPTANCE_V1.md:31](docs/ACCEPTANCE_V1.md#L31)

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
- `docs/reviews/2026-11-25-wp2-security-request.md`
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