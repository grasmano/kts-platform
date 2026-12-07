# Проверочное ревью Gate 5, цикл 3 — дифф исправлений цикла 2

Решение владельца 07.12.2026 (D-67): исправить оставшиеся находки
`docs/reviews/2026-12-07-gate5-verify-2.md` и проверить **только дифф исправлений** на той же
модели (Astra, high). База — `36a9719` (код цикла 2 — `9b0ba67`; после него только результат
ревью и журнал). Проверить по таблице, закрыта ли каждая находка по существу. Новые находки —
только [P1] или внесённые самими исправлениями. Полный аудит заново не проводить. Устройство —
D-73, «Исправления по проверочному ревью Gate 5», пункт «цикл 3». U — `tests/unit/`,
I — `tests/integration/`.

Тесты, которым нужен `sh` (`test_backup_script.py` — 18, `test_backup_run.py` — 8,
`test_release_check.py` — 7), прогнаны в Git Bash: все зелёные. В полном прогоне скрипта ревью
на Windows они пропускаются (нет `sh` в PATH), в CI на Linux выполняются. Поправка к запросу
цикла 2: там было «25 passed» — ошибка сложения двух запусков; тестов было 18.

| № | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | `disk-check.sh` вызывает `report.sh` напрямую | Обе ветви — `sh "$here/report.sh" DISK …`; ни один скрипт `deploy/prod/**` не вызывает другой без `sh` | I `test_deploy_prod.py::test_no_script_runs_another_without_sh` |
| 2 | Проверка выпуска пропускает входы сборки | Новый `deploy/prod/server/release_check.sh <папка>`: скрипты (и `sh -n`), Compose, четыре Dockerfile и всё, что их `COPY` берут из контекста (`requirements.lock`, `app/`, `migrations/` с `versions/`, `Caddyfile`, `backup.sh`), юниты, шаблоны окружения. Вызывают `setup.sh` до изменения SSH и `release.sh unpack` — списком из самого архива | U `test_release_check.py` (целый выпуск; без `requirements.lock`, `compose.prod.yml`, `Caddyfile`, `report.sh`, `migrations/versions`; скрипт с ошибкой синтаксиса); I `test_deploy_prod.py::test_the_release_check_covers_every_build_input` (сверка с `COPY` всех Dockerfile), `::test_setup_checks_the_whole_release_before_ssh` |
| 7 | Ключ хоста: длина поля внутри блоба не проверяется | `ssh_fields`: блоб разбирается на строки SSH (4 байта длины + данные) до конца без остатка; `host_key_ok`: первая строка — тип строки `known_hosts`; ed25519 — длины `11 32`; ecdsa — `19 8 65/97/133` и кривая равна типу; RSA — `7`, `e` от 1 до 8 байт, `n` ≥ 257 | U `test_backup_script.py::test_an_sftp_storage_without_a_pinned_host_key_is_refused` (внутренняя длина 31 при 32 байтах, лишний байт, чужая кривая, короткий модуль RSA); `::test_a_pinned_key_or_another_storage_passes_the_check` (ed25519, ecdsa, RSA, две строки) |
| Н3 | Нет проверки `stored_files` в манифесте | `restore_drill.stored_count_problem`: число манифеста равно числу хранимых файлов восстановленной базы, иначе ошибка S14; `backup_drill.sh` проверяет строку отчёта и `stored_files == 1` в манифесте копии A | U `test_restore_drill.py::test_the_manifest_counts_the_stored_files_of_the_database`; CI `prod-stack` |
| Н [P2] | Календарь: год 10000 — молчаливая очистка | Значение, которое нельзя показать как ДД.ММ.ГГГГ, остаётся видимым как пришло и отклоняется проверкой; пустое значение — очистка без ошибки | U `test_web_forms.py::test_a_date_field_shows_and_sends_its_formats` (`pickedLate`, `cleared`) |
