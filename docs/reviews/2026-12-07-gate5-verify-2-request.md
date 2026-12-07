# Проверочное ревью Gate 5, цикл 2 — дифф исправлений, обе порции

Решение владельца 07.12.2026 (D-67): исправить все находки проверочного ревью и проверить
**только дифф исправлений** на той же модели (Astra, high). База — `5b898ef`, коммит, на котором шли
`docs/reviews/2026-12-07-gate5-verify-production.md` и `docs/reviews/2026-12-07-gate5-verify-app.md`.
Проверить по таблице ниже, закрыта ли каждая находка по существу. Новые находки — только [P1] или
внесённые самими исправлениями. Полный аудит заново не проводить. Устройство исправлений — D-73,
пункт «Исправления по проверочному ревью Gate 5». U — `tests/unit/`, I — `tests/integration/`.

Проверено исполнителем: все тесты из таблицы зелёные; `tests/unit/test_backup_script.py` и
`test_backup_run.py` (нужен `sh`) — 25 passed в Git Bash; в полном прогоне скрипта ревью на Windows
они пропускаются (нет `sh` в PATH), в CI на Linux выполняются. Живая проверка Linux — задание CI
`prod-stack` на этом коммите: настоящий `pg_restore --list`, поворот ключа `age`, отправка в S3
«только запись».

## Порция 1 — production

| № | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | Нет бита исполнения у скриптов юнитов; `setup.sh` включает таймер копий | Юниты: `ExecStart=/bin/sh @REPO@/…`. В Git у скриптов `100755` (в очищенном снимке режимы теряются), но от бита больше ничего не зависит. `setup.sh`: только `enable --now kts-disk.timer`; runbook §2 шаг 7 — `systemctl enable --now kts-backup.timer` после первой копии | I `test_deploy_prod.py::test_timers_run_scripts_through_sh_and_the_backup_timer_waits_for_the_runbook` |
| 2 | Предварительная проверка `setup.sh` неполна | Проверяются `compose.prod.yml`, `Dockerfile`, Dockerfile и файлы Caddy, БД, копий, все скрипты таймеров и runbook; каждый скрипт — `sh -n` | I `::test_setup_checks_every_file_of_the_release_it_relies_on` |
| 7 | Ключ хоста: проходит `ssh-ed25519 AAAA` | Каждая строка — `<хост> <тип> <ключ>`; блоб декодируется, тип в нём равен типу строки, длина — как у ключа (ed25519 — 51 байт, ecdsa ≥ 104, RSA ≥ 279) | U `test_backup_script.py::test_an_sftp_storage_without_a_pinned_host_key_is_refused` (`AAAA`, чужой тип, на байт короче) |
| 8 | Отправка в S3 «только запись» не проверена вживую | `tools/ci/write_only_s3.py` — S3, который отвечает 403 на любой GET, HEAD, DELETE и листинг (как политика только `PutObject`); `tools/ci/write_only_s3.sh` делает копию туда, с порогом 100 КБ (дамп — составной загрузкой), проверяет: ни одного отказа, есть составная загрузка, `sha256sum -c SHA256SUMS` на стороне хранилища. Первый прогон CI нашёл ошибку: rclone делал HEAD на путь назначения, получал 403 и принимал папку за файл; исправлено `--s3-no-head-object` и `/` в конце пути (`9b0ba67`). CI на `9b0ba67` зелёный: копия дошла целиком, 6 запросов, отказов нет | CI `prod-stack`, шаг «Backup into a write-only S3 storage»; U `test_backup_run.py::test_a_copy_is_made_and_sent_without_reading_the_destination` (флаги rclone) |
| 9 | Локальный путь как назначение | `KTS_BACKUP_REMOTE` — только `offsite:<путь>`, тип `s3` или `sftp`; иначе отказ до копии | U `test_backup_run.py::test_only_the_external_storage_counts_as_a_destination` |
| 13 | Файл импорта засчитан по имени из другой папки | `stored_file_problems` сверяет полный путь `logistics_audit/files/<sha256>.xlsx` | U `test_restore_drill.py::test_a_stored_file_counts_only_at_its_own_path` |
| 15 | Повтор строки `SHA256SUMS`, лишний файл манифеста | Повтор — ошибка; файлы манифеста — ровно два зашифрованных | U `::test_a_repeated_or_extra_entry_is_a_problem` |
| 19 | Runbook не собирает `kts-backup` для `scan.sh` | `kc --profile backup build` в §2, §4 (выпуск и плановые обновления), §7 | I `test_deploy_prod.py::test_the_runbook_builds_every_scanned_image_from_the_current_release` |
| 22 | Нет поворота ключа `age` в S14 | `backup_drill.sh`: после поворота ключей приложения — новый ключ `age` и копия B; копия A новым ключом `age` не открывается («database restore failed»), своими ключами — восстанавливается; копия B только новыми ключами — восстанавливается | CI `prod-stack`, шаг «Backup, key rotation and restore drill» |
| 23 | `verify.sh` не сверяет работающие контейнеры; второй проход Trivy глушит ошибку | Образ каждого работающего контейнера стека должен быть в записи Trivy с `PASS` (любой записи сервера: после отката без мигратора caddy и postgres могут остаться на образах нового выпуска); второй проход: сбой сканера — `FAIL` с отметкой «list is incomplete» | I `::test_verify_checks_the_running_containers_and_scan_never_hides_a_failure` |
| Н1 | Нет `pg_restore --list` | Дамп по пути в `age` через `tee` идёт в именованный канал; `pg_restore --list` читает оглавление, `cat` дочитывает остаток; статусы `pg_dump`, `tee`, `pg_restore` — в отдельных файлах. Нечитаемый дамп — «the dump does not read back», копии нет, `.work-*` удалён | U `test_backup_run.py::test_a_dump_that_does_not_read_back_is_no_copy`; вживую — CI |
| Н2 | `kc` относительный: после `switch` — прежнее дерево | `kc` = `sudo sh /opt/kts/platform/deploy/prod/kts-compose.sh` (обёртка берёт каталог из своего пути через ссылку); `cd /opt/kts/platform` после каждого `switch` | I `::test_the_runbook_builds_every_scanned_image_from_the_current_release` |
| Н3 [P2] | `stored_files` до конца запроса | Число — подзапросом в манифесте, в той же транзакции; список для сверки читается после `wait` | U `test_backup_run.py::test_a_copy_is_made_and_sent_without_reading_the_destination` («stored files 1») |

Попутно (CI 07.12.2026, до этого ревью): `backup_drill.sh` отдаёт копии пользователю раннера
(`chown`), worker стартует после здорового web (гонка копирования образа в новый том `uploads`).

## Порция 2 — приложение и передача

| № | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | Оценки часов проверяются в рабочей копии | Упаковщик сам отказывает при оценке в передаваемом файле коммита (`with_estimates`, отказ только с путями); тест читает ZIP из `HEAD` | U `test_handover.py::test_hour_estimates_are_found_in_what_is_handed_over`, `::test_the_package_of_head_names_no_hours` |
| 2 | `tests/fixtures/synthetic/var/…` проходит | Правила путей `DENY_PATH` действуют везде; исключение каталога — только для таблиц и документов (`DATA_PATH`); так же в `codex_review.ps1` (`$dataPath`); `env` добавлен к запрещённым расширениям | U `::test_forbidden_paths` (`synthetic/var/fq01.md`, `synthetic/data/x.txt`, `synthetic/.env`, `synthetic/x.env`, `synthetic/orders.csv`), `::test_rules_match_the_review_snapshot` |
| 7 | Выводы FQ01 шире результатов | Анализ, выводы 2–3, и D-74: сравнение по `N` — только на 13 неделях; рост смещения с горизонтом — только для `N` = 104; снижение продаж — «согласуется, но не доказано» | — (документы) |
| Н [P1] | `day` превращает восьмизначное количество в дату | `format_day` считает датой только строку `ГГГГ-ММ-ДД` (`ISO_DAY`) | U `test_web_forms.py::test_the_day_filter_shows_dates_the_european_way` (`20261207`, `-20261207`, `2026-W49-1`) |
| Н [P2] | Календарь пропускает 1899 год | `min` поля — не раньше `1900-01-01`; выбор в календаре проходит ту же проверку, что ввод | U `test_web_forms.py::test_a_date_field_shows_and_sends_its_formats` (`pickedEarly`) |
