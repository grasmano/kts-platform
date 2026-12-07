# Ревью Codex: gate5-verify-production

| Поле | Значение |
|---|---|
| Дата | 2026-12-07 10:23 +02:00 |
| Модель | `gpt-6.2-astra`, effort `high` (профиль `deep`); Codex CLI 0.172.0; подтверждено логом CLI: `gpt-6.2-astra` и `high` |
| Токены | 103,229 (1 запуск(а)) |
| Режим | `codex exec` с промптом ревью, read-only, без пользовательского конфига, очищенный снимок; сессия 01a24f93-d679-75b1-ac6e-bcf7a8c798e2; продолжений: 0 |
| Промпт | `.claude/review-prompts/codex-verify-review.md` |
| Фокус | `docs/reviews/2026-12-07-gate5-verify-production-request.md` |
| База | 09c3325 (09c3325) |
| Файлов в снимке | 607; изменений относительно базы: 48 |
| Тесты | PRE_REVIEW_TESTS=PASS SKIPPED [1] tests\modules\logistics_audit\test_parity.py:92: parity on real files: set KTS_LA_PARITY_OLD_REPO (D-57) SKIPPED [3] tests\unit\test_backup_script.py:39: sh is not installed SKIPPED [3] tests\unit\test_backup_script.py:49: sh is not installed SKIPPED [1] tests\unit\test_backup_script.py:66: sh is not installed 2003 passed, 8 skipped in 1786.95s (0:29:46) |
| **Вердикт** | **CHANGES REQUESTED** (explicit) |

## Результат

**Gate 5, порция 1 — остаются блокирующие [P1].** На чистом VPS инструкция пропускает сборку образа `kts-backup`, который требует серверный Trivy. В скрипте копирования исчезла обязательная проверка `pg_restore --list`. Кроме того, при локальном пути в `KTS_BACKUP_REMOTE` сервер по-прежнему может сообщить об успешной внешней копии.

Проверил незакоммиченный дифф и новые файлы относительно локального `4698eb0`, помеченного `baseline 09c3325`. Отдельного Git-объекта `09c3325` в очищенном снимке нет. Проверки состава Compose, режимов файлов в `git archive` и примеров ниже выполнил локально, без записи файлов и сетевых запросов. Полный pytest и staging повторно не запускал. Результат `2003 passed, 8 skipped` относится к предоставленному прогону.

### Установка и сервер

| № | Статус | Результат проверки |
|---|---|---|
| 1 | `PARTIALLY RESOLVED` [P1] | RUNBOOK §2 запускает таймер после ручной копии, а `verify.sh:67` проверяет активность и следующий запуск. Но в Git-снимке `kts-compose.sh`, `disk-check.sh` и `report.sh` имеют режим `100644`. Проверил `git archive` в памяти — у всех трёх отсутствует бит исполнения. Юниты запускают их напрямую. На выпуске с такими режимами первая копия остановится на `ExecStart`, до включения таймера. Кроме того, `setup.sh:180` уже выполняет `enable`, поэтому перезагрузка между настройкой и первой копией запустит таймер раньше предусмотренного шага. |
| 2 | `PARTIALLY RESOLVED` [P1] | Инструкция теперь доставляет архив тега целиком. Исходная ошибка с отсутствующим `platform.env.example` устранена. Однако `setup.sh:53` проверяет `-f` для обёртки и скриптов, которые systemd должен исполнять, и пропускает `compose.prod.yml`. Показанный в п. 1 выпуск проходит предварительную проверку, после чего `setup.sh` меняет SSH. Проверять нужно и необходимые файлы состава, и возможность их запуска предусмотренным способом. |
| 3 | `RESOLVED` | RUNBOOK §2 задаёт пароль через `passwd` и сохраняет исходную root-сессию до успешного `sudo -v` во второй сессии. В §7 пароль `sudo` вводится в терминале A, поток данных поступает через FIFO. Проверка реального входа закреплена в п. 4 серверного листа. |
| 4 | `RESOLVED` | Для штатного архива `release.sh:40` распаковывает выпуск во временный каталог, назначает `root:root`, снимает `go-w` и переключает ссылку через `mv -T`. `setup.sh:65` проверяет дерево и родительские каталоги до настройки SSH. Исходный сценарий с редактированием пользователем файла действующего таймера закрыт. |
| 5 | `RESOLVED` [P2] | `setup.sh:121` добавляет разрешение для адреса администратора и удаляет прежнее `allow 22/tcp`. `verify.sh:40` проверяет источники правил порта 22. |

### Секреты и резервные копии

| № | Статус | Результат проверки |
|---|---|---|
| 6 | `RESOLVED` | `01-roles.sh:28` передаёт `psql` имена переменных через `\getenv` в закрытом heredoc. Значения трёх паролей отсутствуют в аргументах `psql`. |
| 7 | `PARTIALLY RESOLVED` [P1] | Для корректной конфигурации SFTP ключ закрепляется через `RCLONE_CONFIG_OFFSITE_KNOWN_HOSTS_FILE`. Осталось требование владельца об отказе **до создания копии** при неверной строке. Проверил выражение из `backup.sh:45` — оно принимает `[storage.example]:23 ssh-ed25519 AAAA`. Это три нулевых байта после декодирования, заведомо некорректный SSH-ключ. Скрипт проходит предварительную проверку и создаёт копию до вызова rclone. Тесты этот случай пропускают. |
| 8 | `PARTIALLY RESOLVED` [P1] | В `backup.sh:206` появились флаги отключения проверок назначения, bucket и HEAD после загрузки. `test_rclone_never_reads_the_destination` сравнивает текст команды, а `prod-stack` запускает копирование в локальном режиме. Для исходного сценария с разрешённым `PutObject` и запрещёнными операциями чтения нет проверки успешной отправки. Отказ `403` в текущей версии я не установил. |
| 9 | `PARTIALLY RESOLVED` [P1] | Пустое значение теперь вызывает ошибку. Но `KTS_BACKUP_REMOTE=/backups/local` тоже проходит `backup.sh:36`. Для rclone это локальный каталог на доступном для записи томе. После копирования скрипт печатает `backup: sent`, а `verify.sh:101` допускает такую конфигурацию. При потере VPS исчезнут обе копии. В production следует проверять именованное назначение `offsite:` и поддерживаемый внешний backend. |
| 10 | `RESOLVED` | `pg_dump` и `tar` передают содержимое непосредственно в `age`. Прерывание процесса больше не оставляет открытые `db.dump` или `uploads.tar` на томе копий. Отдельная регрессия проверки дампа приведена ниже. |
| 11 | `RESOLVED` | В `report.sh:18` встроенный `printf` передаёт URL через stdin в `curl --config -`. Токен отсутствует в `argv` процесса `curl`. |
| 12 | `RESOLVED` | `backup.sh:76` экспортирует снимок в открытой транзакции `REPEATABLE READ, READ ONLY`. `pg_dump` получает его через `--snapshot`. Версии ключей и числа строк читаются той же сессией до `COMMIT`. При ротации `p1 → p2` после экспорта и дамп, и манифест сохраняют состояние `p1`. |
| 13 | `PARTIALLY RESOLVED` [P1] | При создании копии скрипт проверяет точный путь из снимка по списку `tar`. При восстановлении `stored_file_problems()` отбрасывает каталог через `Path(...).name`. Локальный вызов с правильным содержимым только в `logistics_audit/files/other/<sha>.xlsx` вернул `[]`. S14 примет файл, хотя по ожидаемому приложением пути `logistics_audit/files/<sha>.xlsx` его нет. Нужна сверка полного относительного пути и SHA-256. |
| 14 | `RESOLVED` | Решение владельца от 07.12 согласовано в D-73, `SECURITY_BASELINE.md` §14, `ARCHITECTURE.md` §11 и Compose. Постоянного тома `exports` нет, архивируется `uploads`. |

### Восстановление, CI и выпуск

| № | Статус | Результат проверки |
|---|---|---|
| 15 | `PARTIALLY RESOLVED` [P1] | Пустой и неполный `SHA256SUMS`, а также несовпадение вычисленной суммы теперь останавливают восстановление до Docker. Однако `restore_drill.py:157` перезаписывает предыдущую сумму при повторе имени. Проверил случай с двумя противоречащими строками для `db.dump.age`, где последняя верна — результат `[]`. Лишний файл в `manifest.files` также дал `[]`. Для строгой проверки нужны однократное перечисление каждого файла и точное совпадение наборов имён. |
| 16 | `RESOLVED` | Числа строк сверяются до миграций по объединению имён таблиц. Пересчитал исходный пример — из 10 000 строк осталась 1, потеря 9 999, результат `rows differ`. Отсутствие `row_counts` останавливает проверку. |
| 17 | `RESOLVED` | В `restore_drill.py:388` БД и web получают только внутреннюю сеть. При `--serve` в обе сети подключается TCP-пересыльщик с фиксированным назначением. Публикация ограничена `127.0.0.1`, ключи приложения пересыльщику не передаются. |
| 18 | `RESOLVED` | `_failed()` возвращает этап и коды завершения. Исходный `stderr` PostgreSQL выводится при `--verbose` в терминал. В Markdown-отчёт текст `DETAIL` не попадает. |
| 19 | `PARTIALLY RESOLVED` [P1] | RUNBOOK §7 теперь собирает `kts-platform` до восстановления `uploads`. Но обязательный следующий шаг `scan.sh` требует также `kts-backup:<тег>`. Локально `docker compose config --services` показал пять сервисов без `backup`. С `--profile backup` появился шестой. На чистом VPS инструкция останавливается до подъёма БД. Для §2, §4 и §7 нужна сборка с профилем `backup`, как уже сделано в §6. |
| 20 | `RESOLVED` | Для совместимой добавочной миграции §4 переключает тег и выполняет `kc up -d --no-deps --wait web worker`. Старый мигратор при этой команде не запускается. Отдельная проблема рабочего каталога после переключения описана ниже. |
| 21 | `RESOLVED` | Фактическое исправление в `backup_drill.sh:56` запускает `cp` от `0:0`, затем делает `chown` на UID/GID runner и выдаёт владельцу `u+rwX`. Это закрывает исходный отказ записи и позволяет runner сохранить отчёт. |
| 22 | `PARTIALLY RESOLVED` [P1] | CI создаёт по одной записи TOTP и секрета интеграции, меняет оба ключа приложения и проверяет ненулевую расшифровку при возврате старых версий. Но S14 прямо включает ротацию **`age` и TOTP**. В `backup_drill.sh:26` пара `age` создаётся один раз. В шагах 3 и 4 используется один и тот же `age-identity.txt`. Сценарий отказа новой identity и восстановления старой identity отсутствует. [Критерий S14](<snapshot>/docs/ACCEPTANCE_V1.md:41) |
| 23 | `PARTIALLY RESOLVED` [P1] | Сервер сканирует локальные образы закреплённым Trivy и сохраняет ID. Однако `images_scanned()` сравнивает запись с `docker image inspect <тег>`, без проверки `.Image` работающих контейнеров. После пересборки и сканирования того же тега старый контейнер может продолжать работу, а проверочный лист покажет `PASS`. Следует сверять ID запущенных контейнеров с успешными записями сканирования, в том числе после частичного отката. Второй проход Trivy также подавляет ошибку сканера через `\|\| true`, поэтому перечень High/Critical для гейта может отсутствовать при `PASS`. [Проверка ID](<snapshot>/deploy/prod/server/verify.sh:57) |

### Новые находки, вызванные исправлениями

1. **[P1] Удалена обязательная проверка читаемости каждого дампа.** В базе сравнения `backup.sh` выполнял `pg_restore --list`. После перехода на потоковое шифрование проверяются код `pg_dump` и SHA-256 шифротекста. Читаемость оглавления дампа больше никто не проверяет перед отправкой `BACKUP ok`. §14 и D-73 требуют эту проверку для каждой копии. Её нужно вернуть на потоке с контролем результата и тестом отказа, сохранив шифрование без открытого файла на диске. [Скрипт копии](<snapshot>/deploy/prod/backup/backup.sh:91) · [Требование §14](<snapshot>/docs/SECURITY_BASELINE.md:472)
2. **[P1] При выпуске из уже открытой оболочки прежний код может получить новый тег.** RUNBOOK определяет `kc` через относительный `deploy/prod/kts-compose.sh`. Если администратор начал работу в `/opt/kts/platform`, атомарная замена ссылки сохраняет рабочий каталог его процесса в прежнем выпуске. Следующий `kc build` из той же оболочки может собрать прежнее дерево с новым `KTS_RELEASE`. Использование абсолютного пути к обёртке или явный `cd /opt/kts/platform` сразу после каждого `switch` устраняет этот сценарий. [Определение `kc`](<snapshot>/docs/RUNBOOK.md:12) · [Последовательность выпуска](<snapshot>/docs/RUNBOOK.md:165)
3. **[P2] Число `stored_files` в манифесте может оказаться заниженным.** Запрос списка передаётся `psql` асинхронно. Затем оболочка считает строки `files.txt`, не получив подтверждения, что запрос завершился. При задержке БД манифест может получить `0`, хотя последующая проверка после `wait` найдёт файл. Число следует вычислять в той же SQL-транзакции либо читать после подтверждения завершения запроса. [Формирование счётчика](<snapshot>/deploy/prod/backup/backup.sh:123)

По D-67 рекомендую владельцу разрешить исправление перечисленных [P1] и узкую проверку их диффа. До решения владельца следующий цикл не запускается.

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
- `deploy/prod/server/release.sh`
- `deploy/prod/server/report.sh`
- `deploy/prod/server/scan.sh`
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
- `docs/reviews/2026-12-04-gate5-app.md`
- `docs/reviews/2026-12-04-gate5-portion-1-request.md`
- `docs/reviews/2026-12-04-gate5-portion-2-request.md`
- `docs/reviews/2026-12-04-gate5-production.md`
- `docs/reviews/2026-12-04-wp7-verify-3.md`
- `docs/reviews/2026-12-04-wp7-verify-3-request.md`
- `docs/reviews/2026-12-04-wp7-verify-4.md`
- `docs/reviews/2026-12-04-wp7-verify-4-request.md`
- `docs/reviews/2026-12-07-gate5-verify-app-request.md`
- `docs/reviews/2026-12-07-gate5-verify-production-request.md`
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
- `tests/unit/test_backup_script.py`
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
- `tools/ci/backup_drill.sh`
- `tools/ci/seed_encrypted.py`
- `tools/codex_review.ps1`
- `tools/handover/handover_package.py`
- `tools/handover/schema_doc.py`
- `tools/la_parity/limits.py`
- `tools/la_parity/old_side.py`
- `tools/la_parity/snapshot.py`

</details>