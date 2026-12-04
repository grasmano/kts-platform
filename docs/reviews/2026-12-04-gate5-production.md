# Ревью Codex: gate5-production

| Поле | Значение |
|---|---|
| Дата | 2026-12-04 22:55 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | 83,336 (1 запуск(а)) |
| Режим | `codex exec` с промптом ревью, read-only, без пользовательского конфига, очищенный снимок; сессия 01a242d2-8f2e-7601-a9f5-82b0cfdcfe30; продолжений: 0 |
| Промпт | `.claude/review-prompts/codex-gate-review.md` |
| Фокус | `docs/reviews/2026-12-04-gate5-portion-1-request.md` |
| База | gate-4-orders (374b058) |
| Файлов в снимке | 598; изменений относительно базы: 97 |
| Тесты | PRE_REVIEW_TESTS=PASS ........................................................................ [ 98%] .....................................                                    [100%] =========================== short test summary info =========================== SKIPPED [1] tests\modules\logistics_audit\test_parity.py:92: parity on real files: set KTS_LA_PARITY_OLD_REPO (D-57) 1980 passed, 1 skipped in 962.84s (0:16:02) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

### Установка и эксплуатация сервера

1. **[P1] Ночные копии не запускаются после установки.** `deploy/prod/server/setup.sh:143` включает `kts-backup.timer` для следующих загрузок, но сразу запускает только `kts-disk.timer`. В `docs/RUNBOOK.md:92` владелец один раз запускает сам сервис копирования. После этого `verify.sh:63` покажет `OK` по `is-enabled`, хотя следующего запуска в 02:00 нет. На VPS без перезагрузки возраст единственной копии превысит 24 часа. После первой успешной копии таймер должен быть активен, а проверка должна подтвердить время следующего запуска.

2. **[P1] Установка по инструкции останавливается после изменения SSH.** `docs/RUNBOOK.md:30` предписывает скопировать на чистый сервер только каталог `deploy/prod/server`. Затем `deploy/prod/server/setup.sh:131` пытается установить `deploy/prod/platform.env.example`, которого в этом каталоге нет. К этому моменту скрипт уже отключил вход root и перезагрузил sshd. Полный комплект файлов должен быть на месте и проверен до изменения доступа.

3. **[P1] Новый пользователь развёртывания не может выполнить `sudo -v`.** `deploy/prod/server/setup.sh:63` создаёт пользователя с отключённым паролем и добавляет его в группу `sudo`. На штатной Ubuntu членство в этой группе требует пароль пользователя. Вход по SSH-ключу пройдёт, а обязательная проверка `docs/RUNBOOK.md:36` завершится отказом. Кроме того, потоки аварийного восстановления в `docs/RUNBOOK.md:229` вызывают `sudo` через SSH без терминала. Обе операции должны работать с предусмотренной процедурой авторизации до отключения исходного административного доступа.

4. **[P1] Таймеры root исполняют файлы, доступные на запись пользователю развёртывания.** `docs/RUNBOOK.md:40` передаёт этому пользователю `/opt/kts`, а `deploy/prod/server/systemd/kts-disk.service:6` запускает скрипт прямо из его рабочей копии. Изменённый файл будет выполнен от root при следующей ежечасной проверке, без подтверждения `sudo`. То же относится к обёртке Compose и конфигурации ночной копии. Исполняемые root файлы и их родительские каталоги должны находиться под контролем root.

5. **[P2] Повторная настройка с адресом администратора сохраняет прежний общий доступ к SSH.** `deploy/prod/server/setup.sh:87` добавляет узкое правило UFW. Если первый запуск разрешил `22/tcp` всем, широкое правило остаётся действующим. `deploy/prod/server/verify.sh:27` проверяет только номер порта и покажет `OK`. При заданном адресе нужно проверять также разрешённые источники подключения.

### Секреты и внешнее хранилище

6. **[P1] Пароли рабочих ролей БД видны в аргументах процесса.** `deploy/prod/initdb/01-roles.sh:27` передаёт пароли `kts_owner`, `kts_web` и `kts_backup` в параметрах `psql --set`. Во время инициализации значения доступны при просмотре командной строки процесса на хосте. Это в том числе пароль владельца схем. `psql` должен получать эти значения без помещения в `argv`.

7. **[P1] Для Storage Box не проверяется подлинность SSH-сервера.** `compose.prod.yml:210` передаёт rclone адрес SFTP, логин и пароль, но не задаёт `known_hosts_file` и не подключает файл доверенных ключей. В таком режиме SFTP-бэкенд rclone не проверяет ключ хоста. При подмене адресата пароль внешнего хранилища получит другой сервер. Для этого предусмотренного D-73 варианта передача учётных данных должна требовать совпадения заранее проверенного ключа хоста.

8. **[P1] Отправка в S3 требует прав сверх обещанного режима «только запись».** В `deploy/prod/backup/backup.sh:103` `--no-traverse` отключает обход каталога, но `rclone copy --immutable` по-прежнему проверяет отдельные объекты назначения. Для учётной записи только с `PutObject` запрос `HeadObject` может вернуть `403`, и ночная отправка завершится ошибкой. Проверка с `local`-хранилищем этого условия не охватывает. Отправка должна проходить с фактической политикой записи без выдачи серверу права читать резервные копии.

9. **[P1] Пустое назначение считается успешной внешней копией.** В `deploy/prod/backup/backup.sh:105` отсутствие `KTS_BACKUP_REMOTE` даёт только предупреждение и код выхода 0. Поэтому `kts-backup.service:10` отправляет отметку `BACKUP ok`, хотя при потере VPS восстановить данные будет неоткуда. Для production успех должен означать завершённую отправку во внешнее хранилище. Локальный режим CI должен выбираться явно.

10. **[P1] Аварийное завершение оставляет незашифрованные данные на постоянном томе.** `deploy/prod/backup/backup.sh:29` создаёт рабочий каталог в `/backups`, куда записывает открытые `db.dump` и `uploads.tar`. При отключении питания или `SIGKILL` обработчик `trap` не выполнится. Следующие прогоны удаляют только каталоги `2*/`, поэтому `.work-*` с данными и PII сохранится и после успешных копий. Создание копии должно исключать такой остаток при прерывании между выгрузкой и шифрованием.

11. **[P1] Секретный адрес мониторинга виден другим локальным процессам.** `deploy/prod/server/report.sh:14` передаёт полный ping URL аргументом `curl`. Для предусмотренного в D-73 сервиса с токеном в URL этот токен доступен в командной строке, несмотря на права `0600` у `monitor.env`. Его обладатель может отправлять ложные отметки об успехе копий. URL должен передаваться без раскрытия в списке процессов.

### Полнота копии и восстановление

12. **[P1] Манифест может указать ключ, которым дамп не расшифровывается.** `deploy/prod/backup/backup.sh:36` завершает `pg_dump`, а запрос версий ключей на строке 52 открывает новое соединение с живой БД. Если между операциями прошла ротация `p1 → p2`, дамп содержит секреты под `p1`, а манифест укажет только `p2`. Восстановление с версиями, выбранными по инструкции §6.1, потеряет доступ к TOTP. Версии ключей и контрольные числа строк должны относиться к тому же снимку, что и дамп.

13. **[P1] Копия может содержать запись об импорте без соответствующего файла.** `deploy/prod/backup/backup.sh:40` архивирует `uploads` после снимка БД. Если за это время администратор удалит импорт, в дампе останется запись, а в архиве файла уже не будет. Проверка в `deploy/prod/restore_drill.py:309` выполнит только `tar -t` и примет даже корректный пустой tar. В восстановленном состоянии каждому сохраняемому импорту должен соответствовать файл с ожидаемой контрольной суммой.

14. **[P1] Том `exports` выпал из состава копии.** `compose.prod.yml:214` подключает к сервису копирования только `uploads` и `backups`. В `deploy/prod/backup/backup.sh:40` также архивируется только `uploads`. `SECURITY_BASELINE.md` §14 прямо требует архивировать оба тома, а `ARCHITECTURE.md:577` перечисляет `exports` среди постоянных томов. Файл из `exports` восстановить этой процедурой невозможно. Если выгрузки предполагаются исключительно временными, изменение этого требования требует решения владельца.

15. **[P1] Проверка целостности принимает пустой `SHA256SUMS` и продолжает восстановление при несовпадении суммы.** `deploy/prod/restore_drill.py:96` проверяет только перечисленные строки. На пустом списке функция возвращает успех, что я подтвердил локальным вызовом. При обнаруженном несовпадении строка 238 записывает ошибку, после чего выполнение доходит до `pg_restore` под суперпользователем. Массива `files` из манифеста скрипт также не сверяет. До обработки архива должны быть проверены оба ожидаемых файла, а ошибка должна остановить восстановление. Это особенно важно для аварийной процедуры `docs/RUNBOOK.md:228`, где проверка перед записью в новую БД вообще пропущена.

16. **[P1] Потеря почти всех строк получает успешную оценку S14.** `deploy/prod/restore_drill.py:122` отмечает потерю данных только при падении счётчика до нуля. Локальный вызов для `core.audit_log` с 10 000 строками в манифесте и одной после восстановления вернул пустой список проблем для этой таблицы. Отсутствие `row_counts` также принимается. Сверка ключевых таблиц по §14 должна обнаруживать такую потерю и отсутствие исходных счётчиков.

17. **[P1] Обязательный вход с TOTP выводит восстановленный экземпляр во внешнюю сеть.** При `--serve` строка `deploy/prod/restore_drill.py:351` создаёт обычную Docker-сеть без `--internal` и подключает к ней web с восстановленными данными и рабочими ключами. Публикация порта на `127.0.0.1` ограничивает входящие соединения, но у контейнера остаётся исходящий маршрут. Вход администратора по S14 должен работать при сохранении изоляции, прямо требуемой §14.

18. **[P1] Отчёт о неудачном восстановлении может сохранить данные клиента.** `deploy/prod/restore_drill.py:223` включает последние 400 символов `stderr` в исключение, а строка 294 записывает его в отчёт. При ошибке ограничения во время `COPY` PostgreSQL может вернуть в `DETAIL` значение конфликтующего поля, например логин пользователя. Такой отчёт затем предлагается приложить к журналу. В отчёте должны оставаться этап и безопасный код ошибки без исходного текста PostgreSQL.

19. **[P1] На чистом аварийном VPS отсутствует образ для восстановления файлов.** `docs/RUNBOOK.md:222` отправляет владельца только к шагам установки 1–4, а строка 224 поднимает только PostgreSQL. Следующая команда восстановления `uploads` на строке 234 уже требует локальный `kts-platform:<тег>`. Сборка приложения находится в пропущенном шаге 5. Нужный образ должен быть подготовлен до распаковки файлов, с сохранением закрытого состояния приложения до окончания восстановления.

20. **[P1] Откат тега ломается даже после совместимой добавочной миграции.** `docs/RUNBOOK.md:153` предписывает запустить старый состав через `kc up -d --wait`. Из-за зависимости в `compose.prod.yml:162` перед запуском web старый образ выполнит `alembic upgrade head`. Если БД уже содержит ревизию нового выпуска, старый образ не сможет разрешить её идентификатор. Совместимость таблиц с прежним кодом здесь не помогает. Процедура должна обеспечивать возврат прежнего приложения на совместимой схеме без запуска мигратора, которому эта ревизия неизвестна.

### CI и выпуск

21. **[P1] На штатном Linux runner задание `prod-stack` останавливается до восстановления и Trivy.** `.github/workflows/ci.yml:112` создаёт каталог `copies` от пользователя runner. На строке 114 копировать в этот bind mount пытается пользователь `postgres` из образа backup, UID 999. При обычных правах каталога `0755` у него нет записи. `chown` выполняется уже после команды, которая завершится отказом. Права источника и назначения должны позволять копирование до запуска `cp`. Представленный результат pytest этот шаг workflow не выполняет.

22. **[P1] CI не проверяет восстановление копии до ротации, заявленное в тестах.** `.github/workflows/ci.yml:108` создаёт один ключ `age` и сразу делает копию свежей БД. До вызова `restore_drill.py` нет пользователя с TOTP, сохранённого секрета интеграции или смены ключа. Поэтому обе проверки расшифровки могут успешно обработать ноль записей. Это расходится с описанием `tests/unit/test_restore_drill.py:3`. Для проверки регрессии S14 нужны синтетические зашифрованные записи, отказ с одними новыми ключами и успешное восстановление старыми версиями.

23. **[P1] В production запускаются образы, отличные от проверенных Trivy.** `.github/workflows/ci.yml:128` сканирует образы `:ci` на runner. `docs/RUNBOOK.md:144` затем заново собирает их на VPS, а строка 159 предписывает периодически пересобирать даже тот же тег с `--no-cache`. Dockerfile устанавливают актуальные на день сборки пакеты. При изменении репозитория пакетов зелёный результат CI уже не характеризует установленный образ. До запуска должна быть прослеживаемая связь между digest каждого развёртываемого образа и результатом его сканирования по §15 п. 5.

VERDICT: CHANGES REQUESTED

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
- `app/catalog/i18n/en.json`
- `app/catalog/i18n/ru.json`
- `app/catalog/models.py`
- `app/catalog/read.py`
- `app/catalog/service.py`
- `app/catalog/templates/catalog_legal_entity.html`
- `app/catalog/templates/catalog_reference.html`
- `app/catalog/web.py`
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
- `app/core/credentials/__init__.py`
- `app/core/credentials/models.py`
- `app/core/credentials/service.py`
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
- `app/core/origin.py`
- `app/core/security/common-passwords.txt`
- `app/core/security/passwords.py`
- `app/core/security/secret_box.py`
- `app/core/security/tokens.py`
- `app/core/security/totp.py`
- `app/core/settings_store.py`
- `app/core/types.py`
- `app/core/web/__init__.py`
- `app/core/web/account_routes.py`
- `app/core/web/admin_routes.py`
- `app/core/web/auth_routes.py`
- `app/core/web/forms.py`
- `app/core/web/integration_routes.py`
- `app/core/web/pages.py`
- `app/core/web/routes.py`
- `app/core/web/static/css/app.css`
- `app/core/web/static/css/tokens.css`
- `app/core/web/static/js/app.js`
- `app/core/web/static/js/forms.js`
- `app/core/web/static/js/theme-init.js`
- `app/core/web/static/vendor/bootstrap/css/bootstrap.min.css`
- `app/core/web/static/vendor/bootstrap/js/bootstrap.bundle.min.js`
- `app/core/web/static/vendor/bootstrap/LICENSE`
- `app/core/web/templates/_forms.html`
- `app/core/web/templates/access.html`
- `app/core/web/templates/account.html`
- `app/core/web/templates/admin_audit.html`
- `app/core/web/templates/admin_errors.html`
- `app/core/web/templates/admin_integration.html`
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
- `app/integrations/erply/allowlist.py`
- `app/integrations/erply/client.py`
- `app/integrations/erply/errors.py`
- `app/integrations/erply/i18n/en.json`
- `app/integrations/erply/i18n/ru.json`
- `app/integrations/erply/models.py`
- `app/integrations/erply/read.py`
- `app/integrations/erply/sample_check.py`
- `app/integrations/erply/schedule.py`
- `app/integrations/erply/sync/__init__.py`
- `app/integrations/erply/sync/catalog.py`
- `app/integrations/erply/sync/documents.py`
- `app/integrations/erply/sync/engine.py`
- `app/integrations/erply/sync/jobs.py`
- `app/integrations/erply/sync/stock.py`
- `app/main.py`
- `app/modules/__init__.py`
- `app/modules/logistics_audit/__init__.py`
- `app/modules/logistics_audit/audit.py`
- `app/modules/logistics_audit/config.py`
- `app/modules/logistics_audit/db.py`
- `app/modules/logistics_audit/db_types.py`
- `app/modules/logistics_audit/errors.py`
- `app/modules/logistics_audit/i18n/__init__.py`
- `app/modules/logistics_audit/i18n/en.json`
- `app/modules/logistics_audit/i18n/ru.json`
- `app/modules/logistics_audit/importers/__init__.py`
- `app/modules/logistics_audit/importers/company_orders.py`
- `app/modules/logistics_audit/importers/dpd_invoice.py`
- `app/modules/logistics_audit/importers/intake.py`
- `app/modules/logistics_audit/importers/kind.py`
- `app/modules/logistics_audit/importers/nbp_rates.py`
- `app/modules/logistics_audit/importers/tariff_csv.py`
- `app/modules/logistics_audit/importers/workbook.py`
- `app/modules/logistics_audit/locks.py`
- `app/modules/logistics_audit/models.py`
- `app/modules/logistics_audit/rates_cli.py`
- `app/modules/logistics_audit/services/__init__.py`
- `app/modules/logistics_audit/services/analysis.py`
- `app/modules/logistics_audit/services/disputed.py`
- `app/modules/logistics_audit/services/imports.py`
- `app/modules/logistics_audit/services/line_price.py`
- `app/modules/logistics_audit/services/linking.py`
- `app/modules/logistics_audit/services/orders.py`
- `app/modules/logistics_audit/services/other_charges.py`
- `app/modules/logistics_audit/services/products.py`
- `app/modules/logistics_audit/services/rates.py`
- `app/modules/logistics_audit/services/reference.py`
- `app/modules/logistics_audit/services/report.py`
- `app/modules/logistics_audit/services/results.py`
- `app/modules/logistics_audit/services/retention.py`
- `app/modules/logistics_audit/services/shipment_results.py`
- `app/modules/logistics_audit/services/surcharges.py`
- `app/modules/logistics_audit/services/tabs.py`
- `app/modules/logistics_audit/services/tariff_audit.py`
- `app/modules/logistics_audit/services/tariffs.py`
- `app/modules/logistics_audit/services/technical_limit.py`
- `app/modules/logistics_audit/services/tolerances.py`
- `app/modules/logistics_audit/services/weight_audit.py`
- `app/modules/logistics_audit/services/weight_steps.py`
- `app/modules/logistics_audit/services/workflow.py`
- `app/modules/logistics_audit/settings_section.py`
- `app/modules/logistics_audit/tariff_cli.py`
- `app/modules/logistics_audit/web/__init__.py`
- `app/modules/logistics_audit/web/api.py`
- `app/modules/logistics_audit/web/context.py`
- `app/modules/logistics_audit/web/page.py`
- `app/modules/logistics_audit/web/static/css/logistics-audit.css`
- `app/modules/logistics_audit/web/static/js/check.js`
- `app/modules/logistics_audit/web/static/js/screen.js`
- `app/modules/logistics_audit/web/static/js/settings.js`
- `app/modules/logistics_audit/web/templates/logistics_audit.html`
- `app/modules/supply_planner/__init__.py`
- `app/modules/supply_planner/domain/__init__.py`
- `app/modules/supply_planner/domain/approval.py`
- `app/modules/supply_planner/domain/calendar.py`
- `app/modules/supply_planner/domain/composition.py`
- `app/modules/supply_planner/domain/cost.py`
- `app/modules/supply_planner/domain/demand.py`
- `app/modules/supply_planner/domain/forecast.py`
- `app/modules/supply_planner/domain/freight.py`
- `app/modules/supply_planner/domain/needs.py`
- `app/modules/supply_planner/domain/orders.py`
- `app/modules/supply_planner/domain/pipeline.py`
- `app/modules/supply_planner/domain/plan.py`
- `app/modules/supply_planner/domain/projection.py`
- `app/modules/supply_planner/domain/quality.py`
- `app/modules/supply_planner/domain/receipts.py`
- `app/modules/supply_planner/domain/recommendation.py`
- `app/modules/supply_planner/domain/variant.py`
- `app/modules/supply_planner/i18n/en.json`
- `app/modules/supply_planner/i18n/ru.json`
- `app/modules/supply_planner/models.py`
- `app/modules/supply_planner/services/__init__.py`
- `app/modules/supply_planner/services/approval.py`
- `app/modules/supply_planner/services/composition.py`
- `app/modules/supply_planner/services/data_quality.py`
- `app/modules/supply_planner/services/demand.py`
- `app/modules/supply_planner/services/drafts.py`
- `app/modules/supply_planner/services/forecast.py`
- `app/modules/supply_planner/services/logistics.py`
- `app/modules/supply_planner/services/needs.py`
- `app/modules/supply_planner/services/order_cost.py`
- `app/modules/supply_planner/services/order_export.py`
- `app/modules/supply_planner/services/order_origin.py`
- `app/modules/supply_planner/services/orders.py`
- `app/modules/supply_planner/services/plan.py`
- `app/modules/supply_planner/services/quality.py`
- `app/modules/supply_planner/services/rates.py`
- `app/modules/supply_planner/services/recalc.py`
- `app/modules/supply_planner/services/reference.py`
- `app/modules/supply_planner/services/rules.py`
- `app/modules/supply_planner/services/run.py`
- `app/modules/supply_planner/services/sku.py`
- `app/modules/supply_planner/services/submission.py`
- `app/modules/supply_planner/services/supply.py`
- `app/modules/supply_planner/services/variants.py`
- `app/modules/supply_planner/services/versioning.py`
- `app/modules/supply_planner/web/__init__.py`
- `app/modules/supply_planner/web/card.py`
- `app/modules/supply_planner/web/data_quality.py`
- `app/modules/supply_planner/web/freshness.py`
- `app/modules/supply_planner/web/logistics.py`
- `app/modules/supply_planner/web/orders.py`
- `app/modules/supply_planner/web/planning.py`
- `app/modules/supply_planner/web/plans.py`
- `app/modules/supply_planner/web/rates.py`
- `app/modules/supply_planner/web/reference.py`
- `app/modules/supply_planner/web/rules.py`
- `app/modules/supply_planner/web/sku.py`
- `app/modules/supply_planner/web/templates/_sp_macros.html`
- `app/modules/supply_planner/web/templates/data_quality.html`
- `app/modules/supply_planner/web/templates/planner_logistics.html`
- `app/modules/supply_planner/web/templates/planner_plan.html`
- `app/modules/supply_planner/web/templates/planner_plans.html`
- `app/modules/supply_planner/web/templates/planner_rates.html`
- `app/modules/supply_planner/web/templates/planner_reference.html`
- `app/modules/supply_planner/web/templates/planner_rules.html`
- `app/modules/supply_planner/web/templates/planner_sku.html`
- `app/modules/supply_planner/web/templates/planner_skus.html`
- `app/modules/supply_planner/web/templates/planning_table.html`
- `app/modules/supply_planner/web/templates/sp_card.html`
- `app/modules/supply_planner/web/templates/sp_card_missing.html`
- `app/modules/supply_planner/web/templates/sp_order.html`
- `app/modules/supply_planner/web/templates/sp_order_variants.html`
- `app/modules/supply_planner/web/templates/sp_orders.html`
- `app/worker.py`
- `CLAUDE.md`
- `compose.prod.yml`
- `compose.yml`
- `deploy/dev/initdb/01-test-database.sql`
- `deploy/dev/initdb/02-app-login.sh`
- `deploy/prod/backup/backup.sh`
- `deploy/prod/backup/Dockerfile`
- `deploy/prod/caddy/Caddyfile`
- `deploy/prod/caddy/Dockerfile`
- `deploy/prod/initdb/01-roles.sh`
- `deploy/prod/kts-compose.sh`
- `deploy/prod/platform.env.example`
- `deploy/prod/postgres/Dockerfile`
- `deploy/prod/restore_drill.py`
- `deploy/prod/server/disk-check.sh`
- `deploy/prod/server/monitor.env.example`
- `deploy/prod/server/report.sh`
- `deploy/prod/server/setup.sh`
- `deploy/prod/server/systemd/kts-backup.service`
- `deploy/prod/server/systemd/kts-backup.timer`
- `deploy/prod/server/systemd/kts-backup-failed.service`
- `deploy/prod/server/systemd/kts-disk.service`
- `deploy/prod/server/systemd/kts-disk.timer`
- `deploy/prod/server/verify.sh`
- `deploy/prod/smoke_check.py`
- `Dockerfile`
- `docs/ACCEPTANCE_V1.md`
- `docs/AI_DEVELOPMENT_WORKFLOW.md`
- `docs/AI_PROJECT_BRIEF.md`
- `docs/analysis/2026-12-01-freight-cost-variants.md`
- `docs/analysis/2026-12-02-wp6-acceptance.md`
- `docs/analysis/2026-12-03-wp7-acceptance.md`
- `docs/analysis/2026-12-04-fq01.md`
- `docs/ARCHITECTURE.md`
- `docs/audit/LOGISTICS_AUDITOR_AUDIT.md`
- `docs/DATA_SCHEMA.md`
- `docs/DATA_SCHEMA_TABLES.md`
- `docs/DECISIONS.md`
- `docs/discovery/ERPLY_DISCOVERY.md`
- `docs/guides/logistics-audit-operator.md`
- `docs/guides/platform-admin.md`
- `docs/guides/supply-planner-user.md`
- `docs/HANDOFF.md`
- `docs/OPEN_QUESTIONS_TRIAGE.md`
- `docs/OUT_OF_SCOPE.md`
- `docs/PROJECT_CONTEXT.md`
- `docs/QUESTIONS_FOR_KTS.md`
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
- `docs/reviews/2026-11-28-wp2-security-verify-3.md`
- `docs/reviews/2026-11-28-wp2-security-verify-3-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-4.md`
- `docs/reviews/2026-11-28-wp2-security-verify-4-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-5.md`
- `docs/reviews/2026-11-28-wp2-security-verify-5-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-6.md`
- `docs/reviews/2026-11-28-wp2-security-verify-6-request.md`
- `docs/reviews/2026-11-28-wp2-security-verify-7.md`
- `docs/reviews/2026-11-28-wp2-security-verify-7-request.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify-2.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify-2-request.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify-3.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify-3-request.md`
- `docs/reviews/2026-11-28-wp3-d55-xlsx-verify-request.md`
- `docs/reviews/2026-11-29-wp3.md`
- `docs/reviews/2026-11-29-wp3-request.md`
- `docs/reviews/2026-11-29-wp3-verify.md`
- `docs/reviews/2026-11-29-wp3-verify-2.md`
- `docs/reviews/2026-11-29-wp3-verify-2-request.md`
- `docs/reviews/2026-11-29-wp3-verify-3.md`
- `docs/reviews/2026-11-29-wp3-verify-3-request.md`
- `docs/reviews/2026-11-29-wp3-verify-4-request.md`
- `docs/reviews/2026-11-29-wp3-verify-request.md`
- `docs/reviews/2026-11-30-wp3-verify-4.md`
- `docs/reviews/2026-11-30-wp3-verify-5.md`
- `docs/reviews/2026-11-30-wp3-verify-5-request.md`
- `docs/reviews/2026-11-30-wp4-request.md`
- `docs/reviews/2026-12-01-wp4.md`
- `docs/reviews/2026-12-01-wp4-verify.md`
- `docs/reviews/2026-12-01-wp4-verify-10.md`
- `docs/reviews/2026-12-01-wp4-verify-10-request.md`
- `docs/reviews/2026-12-01-wp4-verify-11.md`
- `docs/reviews/2026-12-01-wp4-verify-11-request.md`
- `docs/reviews/2026-12-01-wp4-verify-12.md`
- `docs/reviews/2026-12-01-wp4-verify-12-2.md`
- `docs/reviews/2026-12-01-wp4-verify-12-request.md`
- `docs/reviews/2026-12-01-wp4-verify-13.md`
- `docs/reviews/2026-12-01-wp4-verify-13-request.md`
- `docs/reviews/2026-12-01-wp4-verify-14.md`
- `docs/reviews/2026-12-01-wp4-verify-14-request.md`
- `docs/reviews/2026-12-01-wp4-verify-2.md`
- `docs/reviews/2026-12-01-wp4-verify-2-request.md`
- `docs/reviews/2026-12-01-wp4-verify-3.md`
- `docs/reviews/2026-12-01-wp4-verify-3-request.md`
- `docs/reviews/2026-12-01-wp4-verify-4.md`
- `docs/reviews/2026-12-01-wp4-verify-4-request.md`
- `docs/reviews/2026-12-01-wp4-verify-5.md`
- `docs/reviews/2026-12-01-wp4-verify-5-request.md`
- `docs/reviews/2026-12-01-wp4-verify-6.md`
- `docs/reviews/2026-12-01-wp4-verify-6-request.md`
- `docs/reviews/2026-12-01-wp4-verify-7.md`
- `docs/reviews/2026-12-01-wp4-verify-7-request.md`
- `docs/reviews/2026-12-01-wp4-verify-8.md`
- `docs/reviews/2026-12-01-wp4-verify-8-request.md`
- `docs/reviews/2026-12-01-wp4-verify-9.md`
- `docs/reviews/2026-12-01-wp4-verify-9-request.md`
- `docs/reviews/2026-12-01-wp4-verify-request.md`
- `docs/reviews/2026-12-02-wp5.md`
- `docs/reviews/2026-12-02-wp5-request.md`
- `docs/reviews/2026-12-02-wp5-verify.md`
- `docs/reviews/2026-12-02-wp5-verify-2.md`
- `docs/reviews/2026-12-02-wp5-verify-2-request.md`
- `docs/reviews/2026-12-02-wp5-verify-request.md`
- `docs/reviews/2026-12-02-wp6-core.md`
- `docs/reviews/2026-12-02-wp6-core-verify-request.md`
- `docs/reviews/2026-12-02-wp6-data.md`
- `docs/reviews/2026-12-02-wp6-data-verify-request.md`
- `docs/reviews/2026-12-02-wp6-portion-1.md`
- `docs/reviews/2026-12-02-wp6-portion-2.md`
- `docs/reviews/2026-12-02-wp6-verify.md`
- `docs/reviews/2026-12-02-wp6-verify-2-request.md`
- `docs/reviews/2026-12-02-wp6-verify-request.md`
- `docs/reviews/2026-12-03-wp6-verify-2.md`
- `docs/reviews/2026-12-03-wp6-verify-3.md`
- `docs/reviews/2026-12-03-wp6-verify-3-request.md`
- `docs/reviews/2026-12-03-wp6-verify-4.md`
- `docs/reviews/2026-12-03-wp6-verify-4-request.md`
- `docs/reviews/2026-12-03-wp6-verify-5.md`
- `docs/reviews/2026-12-03-wp6-verify-5-request.md`
- `docs/reviews/2026-12-03-wp6-verify-6.md`
- `docs/reviews/2026-12-03-wp6-verify-6-request.md`
- `docs/reviews/2026-12-03-wp7.md`
- `docs/reviews/2026-12-03-wp7-request.md`
- `docs/reviews/2026-12-03-wp7-verify.md`
- `docs/reviews/2026-12-03-wp7-verify-2.md`
- `docs/reviews/2026-12-03-wp7-verify-2-request.md`
- `docs/reviews/2026-12-03-wp7-verify-request.md`
- `docs/reviews/2026-12-04-gate5-portion-1-request.md`
- `docs/reviews/2026-12-04-gate5-portion-2-request.md`
- `docs/reviews/2026-12-04-wp7-verify-3.md`
- `docs/reviews/2026-12-04-wp7-verify-3-request.md`
- `docs/reviews/2026-12-04-wp7-verify-4.md`
- `docs/reviews/2026-12-04-wp7-verify-4-request.md`
- `docs/reviews/README.md`
- `docs/RUNBOOK.md`
- `docs/SCOPE_V1.md`
- `docs/SECURITY_BASELINE.md`
- `docs/SERVER_CHECKLIST.md`
- `docs/THIRD_PARTY.md`
- `docs/WORK_PLAN.md`
- `migrations/__init__.py`
- `migrations/env.py`
- `migrations/script.py.mako`
- `migrations/versions/0001_core_baseline.py`
- `migrations/versions/0002_core_security.py`
- `migrations/versions/0003_logistics_audit_baseline.py`
- `migrations/versions/0004_logistics_audit_active_tariff.py`
- `migrations/versions/0005_core_rate_event.py`
- `migrations/versions/0006_core_integration_credential.py`
- `migrations/versions/0007_catalog_erply_sync.py`
- `migrations/versions/0008_erply_stock.py`
- `migrations/versions/0009_erply_documents.py`
- `migrations/versions/0010_erply_sync_run_account.py`
- `migrations/versions/0011_erply_pause.py`
- `migrations/versions/0012_erply_freshness_account.py`
- `migrations/versions/0013_erply_pending_change.py`
- `migrations/versions/0014_catalog_reference.py`
- `migrations/versions/0015_supply_planner_reference.py`
- `migrations/versions/0016_supply_planner_logistics.py`
- `migrations/versions/0017_supply_planner_sku.py`
- `migrations/versions/0018_supply_planner_rates.py`
- `migrations/versions/0019_supply_planner_demand_marks.py`
- `migrations/versions/0020_supply_planner_plan.py`
- `migrations/versions/0021_supply_planner_overrides.py`
- `migrations/versions/0022_supply_planner_needs.py`
- `migrations/versions/0023_supply_planner_inbound.py`
- `migrations/versions/0024_supply_planner_runs.py`
- `migrations/versions/0025_supply_planner_review_fixes.py`
- `migrations/versions/0026_supply_orders.py`
- `migrations/versions/0027_supply_order_containers.py`
- `migrations/versions/0028_supply_order_frozen_containers.py`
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
- `tests/integration/test_catalog_reference.py`
- `tests/integration/test_cli.py`
- `tests/integration/test_deploy_prod.py`
- `tests/integration/test_erply_review_fixes.py`
- `tests/integration/test_erply_review_fixes_10.py`
- `tests/integration/test_erply_review_fixes_2.py`
- `tests/integration/test_erply_review_fixes_3.py`
- `tests/integration/test_erply_review_fixes_4.py`
- `tests/integration/test_erply_review_fixes_5.py`
- `tests/integration/test_erply_review_fixes_6.py`
- `tests/integration/test_erply_review_fixes_7.py`
- `tests/integration/test_erply_review_fixes_8.py`
- `tests/integration/test_erply_review_fixes_9.py`
- `tests/integration/test_erply_sample_check.py`
- `tests/integration/test_erply_schedule.py`
- `tests/integration/test_erply_sync_catalog.py`
- `tests/integration/test_erply_sync_documents.py`
- `tests/integration/test_erply_sync_stock.py`
- `tests/integration/test_integration_credentials.py`
- `tests/integration/test_jobs.py`
- `tests/integration/test_journal.py`
- `tests/integration/test_migrations.py`
- `tests/integration/test_settings_errors.py`
- `tests/integration/test_settings_sections.py`
- `tests/integration/test_supply_planner_acceptance.py`
- `tests/integration/test_supply_planner_approval.py`
- `tests/integration/test_supply_planner_card.py`
- `tests/integration/test_supply_planner_composition.py`
- `tests/integration/test_supply_planner_data_quality.py`
- `tests/integration/test_supply_planner_demand.py`
- `tests/integration/test_supply_planner_drafts.py`
- `tests/integration/test_supply_planner_forecast.py`
- `tests/integration/test_supply_planner_logistics.py`
- `tests/integration/test_supply_planner_needs.py`
- `tests/integration/test_supply_planner_order_cost.py`
- `tests/integration/test_supply_planner_order_export.py`
- `tests/integration/test_supply_planner_order_receipts.py`
- `tests/integration/test_supply_planner_order_review.py`
- `tests/integration/test_supply_planner_order_screens.py`
- `tests/integration/test_supply_planner_orders.py`
- `tests/integration/test_supply_planner_plan.py`
- `tests/integration/test_supply_planner_quality.py`
- `tests/integration/test_supply_planner_rates.py`
- `tests/integration/test_supply_planner_reference.py`
- `tests/integration/test_supply_planner_review_data.py`
- `tests/integration/test_supply_planner_review_verify.py`
- `tests/integration/test_supply_planner_run.py`
- `tests/integration/test_supply_planner_sku.py`
- `tests/integration/test_supply_planner_supply.py`
- `tests/integration/test_supply_planner_table.py`
- `tests/integration/test_supply_planner_variants.py`
- `tests/integration/test_web_security.py`
- `tests/integration/test_wp2_hardening.py`
- `tests/integration/test_wp2_verify.py`
- `tests/js/app_harness.js`
- `tests/js/forms_harness.js`
- `tests/modules/__init__.py`
- `tests/modules/logistics_audit/__init__.py`
- `tests/modules/logistics_audit/builders.py`
- `tests/modules/logistics_audit/conftest.py`
- `tests/modules/logistics_audit/db.py`
- `tests/modules/logistics_audit/js/check_harness.js`
- `tests/modules/logistics_audit/js/fake_dom.js`
- `tests/modules/logistics_audit/js/screen_harness.js`
- `tests/modules/logistics_audit/js/settings_harness.js`
- `tests/modules/logistics_audit/test_api_actions.py`
- `tests/modules/logistics_audit/test_api_analyses.py`
- `tests/modules/logistics_audit/test_api_card_steps.py`
- `tests/modules/logistics_audit/test_api_check.py`
- `tests/modules/logistics_audit/test_api_limit.py`
- `tests/modules/logistics_audit/test_api_products.py`
- `tests/modules/logistics_audit/test_api_settings.py`
- `tests/modules/logistics_audit/test_api_shipments.py`
- `tests/modules/logistics_audit/test_boundaries.py`
- `tests/modules/logistics_audit/test_company_orders.py`
- `tests/modules/logistics_audit/test_db_types.py`
- `tests/modules/logistics_audit/test_disputed.py`
- `tests/modules/logistics_audit/test_dpd_invoice.py`
- `tests/modules/logistics_audit/test_i18n.py`
- `tests/modules/logistics_audit/test_international_price.py`
- `tests/modules/logistics_audit/test_line_price.py`
- `tests/modules/logistics_audit/test_linking.py`
- `tests/modules/logistics_audit/test_names.py`
- `tests/modules/logistics_audit/test_other_charges.py`
- `tests/modules/logistics_audit/test_parity.py`
- `tests/modules/logistics_audit/test_platform_port.py`
- `tests/modules/logistics_audit/test_price_audit.py`
- `tests/modules/logistics_audit/test_rates.py`
- `tests/modules/logistics_audit/test_reference.py`
- `tests/modules/logistics_audit/test_report.py`
- `tests/modules/logistics_audit/test_report_tabs.py`
- `tests/modules/logistics_audit/test_retention.py`
- `tests/modules/logistics_audit/test_saved_analysis.py`
- `tests/modules/logistics_audit/test_surcharges.py`
- `tests/modules/logistics_audit/test_tariffs.py`
- `tests/modules/logistics_audit/test_tolerances.py`
- `tests/modules/logistics_audit/test_web_access.py`
- `tests/modules/logistics_audit/test_web_check.py`
- `tests/modules/logistics_audit/test_web_screen.py`
- `tests/modules/logistics_audit/test_web_settings.py`
- `tests/modules/logistics_audit/test_web_shell.py`
- `tests/modules/logistics_audit/test_weight_audit.py`
- `tests/unit/__init__.py`
- `tests/unit/test_deploy_config.py`
- `tests/unit/test_erply_client.py`
- `tests/unit/test_files.py`
- `tests/unit/test_handover.py`
- `tests/unit/test_i18n_errors_config.py`
- `tests/unit/test_la_parity.py`
- `tests/unit/test_logging.py`
- `tests/unit/test_process_errors.py`
- `tests/unit/test_restore_drill.py`
- `tests/unit/test_secret_box.py`
- `tests/unit/test_settings_registry.py`
- `tests/unit/test_sp_approval.py`
- `tests/unit/test_sp_calendar.py`
- `tests/unit/test_sp_composition.py`
- `tests/unit/test_sp_cost.py`
- `tests/unit/test_sp_demand.py`
- `tests/unit/test_sp_forecast.py`
- `tests/unit/test_sp_freight.py`
- `tests/unit/test_sp_needs.py`
- `tests/unit/test_sp_order_freight.py`
- `tests/unit/test_sp_orders.py`
- `tests/unit/test_sp_plan.py`
- `tests/unit/test_sp_projection.py`
- `tests/unit/test_sp_quality.py`
- `tests/unit/test_sp_receipts.py`
- `tests/unit/test_sp_recommendation.py`
- `tests/unit/test_sp_review_core.py`
- `tests/unit/test_sp_review_verify.py`
- `tests/unit/test_sp_variant.py`
- `tests/unit/test_third_party.py`
- `tests/unit/test_totp_qr.py`
- `tests/unit/test_types.py`
- `tests/unit/test_web_forms.py`
- `tests/unit/test_web_script.py`
- `tests/unit/test_web_shell.py`
- `tools/check.ps1`
- `tools/codex_review.ps1`
- `tools/handover/handover_package.py`
- `tools/handover/schema_doc.py`
- `tools/la_parity/limits.py`
- `tools/la_parity/old_side.py`
- `tools/la_parity/snapshot.py`

</details>