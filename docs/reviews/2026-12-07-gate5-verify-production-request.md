# Проверочное ревью Gate 5, порция 1 из 2 — production и безопасность

Основное ревью: `docs/reviews/2026-12-04-gate5-production.md` (Astra, high; CHANGES REQUESTED:
22 [P1], 1 [P2]). Модель проверочного — та же (Astra, подтверждено владельцем 04.12.2026). Проверить
**дифф исправлений** (база — `09c3325`, коммит основного ревью) по находкам этой таблицы; новые
находки — только [P1] или внесённые самими исправлениями (D-67). Устройство исправлений — D-73,
пункты «Исправления по основному ревью Gate 5, порция 1» и «Ключ хоста Storage Box».
U — `tests/unit/`, I — `tests/integration/`.

Эта порция — только production-состав, сервер, копии, восстановление, CI и их документы
(`compose.prod.yml`, `deploy/prod/**`, `tools/ci/**`, `.github/workflows/ci.yml`, `docs/RUNBOOK.md`,
`docs/SERVER_CHECKLIST.md`, `docs/SECURITY_BASELINE.md` §14, `docs/ARCHITECTURE.md` §11). Изменения
`app/`, `tools/handover/` и инструкций — порция 2, их не разбирай.

Что проверено вживую исполнителем (07.12.2026, локальный staging, Docker Desktop): стек
`kts-compose.sh up --build --wait` здоров; `smoke_check.py` зелёный, кроме портов 5432 и 8000 —
их на машине разработчика слушают локальный PostgreSQL Windows и посторонний процесс, у контейнеров
staging эти порты не опубликованы; `tools/ci/backup_drill.sh` — результат в разделе ниже. На
сервере (systemd, sshd, ufw, `sudo`) проверить нельзя: это `verify.sh` и проверочный лист владельца.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | Ночные копии не запускаются после установки | `setup.sh` таймер не запускает; RUNBOOK §2 шаг 7 включает его после первой копии; `verify.sh`: `backup_timer_scheduled` (`NextElapseUSecRealtime`) | I `test_deploy_prod.py::test_setup_checks_the_release_before_it_closes_ssh` |
| 2 | Установка останавливается после изменения SSH | `setup.sh` проверяет комплект файлов выпуска и владельца root (`pwd -P` и родители) **до** sshd; RUNBOOK §2: архив `git archive` + `scp`, распаковка `release.sh unpack` | то же |
| 3 | Пользователь развёртывания не может `sudo -v` | Решение владельца 07.12.2026 — вариант «пароль»: RUNBOOK §2 `passwd <пользователь>`; аварийное восстановление — через именованный канал в два терминала (RUNBOOK §7), `sudo` спрашивает пароль в своём терминале; проверочный лист п. 4 | вручную на сервере (лист п. 4) |
| 4 | Таймеры root исполняют файлы, доступные на запись пользователю | `deploy/prod/server/release.sh`: выпуск в `/opt/kts/releases/<тег>`, владелец root, `go-w`, без владельца и прав из архива, не перезаписывается; `/opt/kts/platform` — ссылка, `mv -T`; `verify.sh`: `code_owned_by_root`; лист п. 18 | I `::test_releases_belong_to_root_and_switch_atomically`, `::test_setup_checks_the_release_before_it_closes_ssh` |
| 5 | [P2] Узкое правило SSH не снимает широкое | `setup.sh`: `ufw delete allow 22/tcp` при адресе администратора; `verify.sh [адрес]`: `ssh_only_from_admin` | I `::test_setup_checks_the_release_before_it_closes_ssh` |
| 6 | Пароли ролей БД в аргументах процесса | `initdb/01-roles.sh`: `\getenv` в psql | I `::test_role_passwords_never_reach_a_command_line` |
| 7 | Ключ хоста Storage Box не проверяется | `KTS_OFFSITE_KNOWN_HOSTS` (compose, шаблон, RUNBOOK §2); `backup.sh` отказывает до копии без ключа или с неверной строкой, пишет её во временный файл для rclone | U `test_backup_script.py` (3 теста), I `::test_backup_runs_only_on_demand_with_the_read_only_login` |
| 8 | Отправка в S3 требует прав чтения | `rclone copy --no-check-dest --s3-no-check-bucket --s3-no-head` — без листинга и HEAD | I `::test_rclone_never_reads_the_destination` |
| 9 | Пустое назначение — успешная копия | `backup.sh` отказывает без `KTS_BACKUP_REMOTE`, кроме `KTS_BACKUP_LOCAL_ONLY=1` (CI, staging); `verify.sh` — строка «backups leave the server»; лист п. 15 | U `test_backup_script.py::test_a_copy_that_never_leaves_the_server_fails`; I `::test_the_backup_needs_the_external_storage_unless_told_local` |
| 10 | Незашифрованные данные на томе после сбоя | `pg_dump` и `tar` идут потоком в `age`; `umask 077`; остатки `.work-*` удаляются перед новым запуском | I `::test_no_plain_text_of_a_copy_lands_on_a_disk` |
| 11 | Адрес мониторинга в аргументах `curl` | `report.sh`: `curl --config -` из stdin | I `::test_the_monitoring_url_goes_to_curl_on_stdin` |
| 12 | Манифест и дамп из разных моментов | Сессия psql через fifo: `BEGIN ... REPEATABLE READ, READ ONLY`, `pg_export_snapshot()`; `pg_dump --snapshot`; список файлов и манифест — в той же транзакции до `COMMIT` | I `::test_the_dump_the_manifest_and_the_stored_files_share_one_snapshot`; вживую — `backup_drill.sh` |
| 13 | Запись об импорте без файла в копии | Список хранимых файлов из снимка (`stored_files` в манифесте); каждый должен быть в `uploads.list`, иначе копия — ошибка; `restore_drill.py` сверяет файлы по SHA-256 | то же; U `test_restore_drill.py::test_stored_files_are_checked_by_name_and_content` |
| 14 | Том `exports` выпал из копии | Решение владельца 07.12.2026: тома выгрузок нет, выгрузки формируются в памяти и сразу отдаются; исправлены SECURITY_BASELINE §14 и ARCHITECTURE §11 (D-73) | — (документы) |
| 15 | Пустой `SHA256SUMS`; восстановление при несовпадении | `checksum_problems` строгий (пустой, частичный, лишний файл, несогласие с манифестом); при проблеме — остановка до расшифровки; `--check-only` | U `::test_checksums_find_a_changed_file`, `::test_an_empty_or_partial_checksum_list_is_a_problem`, `::test_the_manifest_and_the_checksum_list_must_agree`, `::test_a_damaged_copy_is_never_restored` |
| 16 | Потеря строк проходит S14 | Строки сравниваются точно и до миграций; копия без `row_counts` отклоняется | U `::test_row_counts_must_match_exactly`, `::test_a_copy_without_row_counts_is_refused` |
| 17 | `--serve` выводит экземпляр во внешнюю сеть | Приложение и БД — только во `--internal` сети; `--serve` публикует пересыльщик TCP без данных, подключённый к обеим сетям | U `::test_serve_keeps_the_application_on_the_internal_network` |
| 18 | Отчёт сохраняет текст ошибок БД | `_failed()` без stderr; подробности — `--verbose` на экран, не в отчёт | U `::test_a_failed_step_never_carries_the_database_text` |
| 19 | На чистом VPS нет образа для восстановления файлов | RUNBOOK §7 шаг 3: `kc build` и `scan.sh` до восстановления | I `::test_the_runbook_rolls_back_without_the_migrator` (шаги §7) |
| 20 | Откат ломается после добавочной миграции | RUNBOOK §4: `release.sh switch <прежний тег>`, `kc up -d --no-deps --wait web worker` | I `::test_the_runbook_rolls_back_without_the_migrator` |
| 21 | `prod-stack` останавливается на Linux runner | `tools/ci/backup_drill.sh`: копии забираются root внутри контейнера в смонтированную папку, `chmod a+rX` | задание CI `prod-stack` |
| 22 | CI не проверяет восстановление до ротации | `backup_drill.sh` + `tools/ci/seed_encrypted.py`: синтетические TOTP и учётные данные интеграции, копия, ротация обоих ключей, отказ с новыми версиями, успех с версиями манифеста; отчёт проверяется по строкам «(1 ok)» | задание CI `prod-stack`; вживую на staging |
| 23 | Работают образы, отличные от проверенных Trivy | `deploy/prod/server/scan.sh` после каждой сборки на сервере, тот же закреплённый Trivy; запись `/var/log/kts/trivy-<тег>.txt` с ID образов; `verify.sh`: `images_scanned`; лист п. 19 | I `::test_the_server_scans_with_the_same_trivy_as_ci` |

## Прогон на staging

07.12.2026, локальный staging (Docker Desktop), свежие тома, одноразовые ключи:

- `tools/ci/backup_drill.sh` — успешно. Наполнение: 1 синтетический пользователь с TOTP, 1
  синтетический пароль интеграции, 1 синтетический хранимый файл импорта (добавлен в
  `tools/ci/seed_encrypted.py` этим исправлением, чтобы сверка файлов шла не по нулю). Копия:
  `stored files 1`. Шаг 3 (только новые версии ключей): отказ — «key versions of the manifest
  present: KTS_TOTP_KEYS lacks s1; KTS_SECRET_KEYS lacks s1», расшифровка 0 ok / 1 failed по обоим
  видам секретов. Шаг 4 (версии манифеста): все строки `OK` — контрольные суммы, строки точно,
  `stored files present and intact (1)`, миграции, TOTP (1 ok), учётные данные (1 ok), `/readyz`.
- Обратный случай находки 13: хранимый файл удалён из `uploads`, запуск копии — код 1, «backup: 1
  stored file(s) of the database are not in the uploads archive»; на томе копий осталась только
  прежняя копия, без `.work-*`.
- `tests/unit/test_backup_script.py` с `sh` (Git Bash): 7 passed.
