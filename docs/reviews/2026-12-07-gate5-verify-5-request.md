# Проверочное ревью Gate 5, цикл 5 — дифф исправлений цикла 4

Цикл — только по решению владельца (D-67; разрешён 07.12.2026, Astra). Проверить **только дифф
исправлений** находок `docs/reviews/2026-12-07-gate5-verify-4.md` на той же модели (Astra, high).
База — коммит с результатом цикла 4 (в команде запуска). Новые находки — только [P1] или внесённые
самими исправлениями. Полный аудит заново не проводить. Устройство — D-73, «Исправления по
проверочному ревью Gate 5», пункт «после цикла 4». U — `tests/unit/`, I — `tests/integration/`.

Тесты с `sh` и символическими ссылками на Windows пропускаются (ссылки — с видимой причиной в
сводке pytest), в CI на Linux выполняются. Дополнительно прогнаны в Linux-контейнере (образ
`kts-backup`) вручную: `release_check.sh` на выпуске `HEAD` — 0; со ссылкой вместо `report.sh`,
с каталогами вместо миграций, с FIFO — 1; `release.sh unpack` от root: целый архив распакован,
архив со ссылкой вместо `release_check.sh` отклонён до запуска чего-либо из выпуска (ссылка вела
на файл с `echo PWNED` — вывода нет). `backup.sh` в образе `kts-backup` с ключом вне кривой:
«ssh: invalid curve point», «nothing was dumped», каталог копий пуст.

| № | Находка | Исправление | Тест |
|---|---|---|---|
| 2 | Каталог с именем `*.py` проходит как миграция | `release_check.sh`: хотя бы один обычный файл — `find migrations/versions -maxdepth 1 -type f -name '*.py'` | U `test_release_check.py::test_a_folder_named_as_a_migration_is_no_migration` (все миграции из `git archive HEAD` заменены каталогами с теми же именами) |
| 7 | Точка ECDSA вне кривой — в положительном тесте; нет теста с настоящим rclone | Положительный пример ECDSA — генератор P-256 (на кривой). Точка вне кривой — `OFF_CURVE`, не в положительных. Новый шаг CI prod-stack `tools/ci/sftp_host_key.sh`: настоящий `backup` из образа с SFTP-хранилищем по адресу RFC 5737, паролем в формате `rclone obscure` (чтобы отказ был из-за ключа, а не пароля) и этим ключом; ждёт ненулевой выход, «ssh: invalid curve point», «nothing was dumped» и неизменный `/backups` | U `test_backup_script.py::test_the_ecdsa_examples_are_what_they_say` (уравнение кривой: генератор на ней, `OFF_CURVE` — нет; тот же ключ в скрипте CI); CI prod-stack «SFTP storage with a host key off its curve» |
| Н | `release_check.sh` от root через ссылку внутри выпуска | Внутри выпуска — только файлы и каталоги (`find ! -type f ! -type d`): `setup.sh` — после проверки владельца дерева, до родительских каталогов и `release_check.sh`, который теперь вызывается по разрешённому пути `$real`; `release.sh unpack` — сразу после `tar`, до `chown`/`chmod` и `release_check.sh`; сам `release_check.sh` — тоже. Ссылка `/opt/kts/platform` вне дерева, не затронута | U `test_release_check.py::test_a_link_inside_the_release_is_refused` (ссылка вместо `release_check.sh` и `report.sh`); I `test_deploy_prod.py::test_setup_checks_the_release_before_it_closes_ssh` (порядок: дерево, ссылки, родители, проверка, SSH), `::test_setup_checks_the_whole_release_before_ssh` (порядок в `release.sh`: `tar`, ссылки, `chmod`, проверка) |
