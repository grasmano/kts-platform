# Проверочное ревью Gate 5, цикл 4 — дифф исправлений цикла 3

Цикл — только по решению владельца (D-67). Проверить **только дифф исправлений** находок
`docs/reviews/2026-12-07-gate5-verify-3.md` на той же модели (Astra, high). База — коммит с
результатом цикла 3 (в команде запуска). Новые находки — только [P1] или внесённые самими
исправлениями. Полный аудит заново не проводить. Устройство — D-73, «Исправления по проверочному
ревью Gate 5», пункт «после цикла 3». U — `tests/unit/`, I — `tests/integration/`.

Тесты с `sh` (`test_backup_script.py` — 19, `test_backup_run.py` — 10, `test_release_check.py` —
11) прогнаны в Git Bash: все зелёные; на Windows в полном прогоне они пропускаются, в CI на Linux
выполняются.

| № | Находка | Исправление | Тест |
|---|---|---|---|
| 2 | Выпуск без `app/cli.py`, `app/worker.py` и с пустыми миграциями проходит | В списке `release_check.sh` — модули, которые запускают сервисы `compose.prod.yml` (`app/main.py`, `app/worker.py`, `app/cli.py`, `app/__init__.py`); в `migrations/versions` — хотя бы один `.py`. Тест комплекта берёт настоящий `git archive HEAD` и удаляет из него по одному обязательному файлу, сохраняя каталог | U `test_release_check.py` (выпуск `HEAD` проходит; без `app/cli.py`, `app/worker.py`, `app/main.py`, `requirements.lock`, `compose.prod.yml`, `Caddyfile`, `report.sh`, `migrations/versions`; без миграций; скрипт с ошибкой синтаксиса); I `test_deploy_prod.py::test_the_release_check_covers_every_build_input` (модули из команд Compose) |
| 7 | Ошибка `base64 -d` теряется в конвейере; точка ECDSA не на кривой принимается | 1) Декодирование проверяется отдельной командой до разбора. 2) До дампа `backup.sh` соединяется с SFTP-хранилищем: `rclone mkdir offsite:<путь>/<метка>` с закреплённым `known_hosts`. Ключ разбирает SSH-библиотека rclone (`golang.org/x/crypto/ssh`), она проверяет точку на кривой; сервер должен предъявить именно этот ключ. Отказ — «the external storage refused the connection …; nothing was dumped», `pg_dump` не запускается. Проверено на образе `kts-backup` (rclone 1.76.0): строка с точкой ECDSA не на кривой — «couldn't parse known_hosts_file: knownhosts: …: ssh: invalid curve point» до соединения | U `test_backup_script.py` (`ED25519*` — символ после ключа); U `test_backup_run.py::test_an_sftp_storage_is_reached_before_anything_is_dumped`, `::test_a_refused_sftp_connection_dumps_nothing` |
| Н | `release_check.sh` запускается от root до проверки владельца | `setup.sh`: сначала владелец и права дерева, затем родительских каталогов, затем `release_check.sh`, затем SSH. `release.sh unpack`: `chown`/`chmod` распакованного, затем `release_check.sh` | I `test_deploy_prod.py::test_setup_checks_the_release_before_it_closes_ssh` (порядок всех четырёх), `::test_setup_checks_the_whole_release_before_ssh` |

Попутно: runbook §2 — пароль Storage Box в формате `rclone obscure` (шаблон окружения это
говорил, runbook — нет; без него rclone не примет пароль).
