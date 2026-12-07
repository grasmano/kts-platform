# Проверочное ревью Gate 5, порция 2 из 2 — приложение и передача

Основное ревью: `docs/reviews/2026-12-04-gate5-app.md` (Astra, high; CHANGES REQUESTED: 10 [P1],
3 [P2]). Модель проверочного — та же (Astra, подтверждено владельцем 04.12.2026). Проверить **дифф
исправлений** (база — `09c3325`, коммит основного ревью) по находкам этой таблицы; новые находки —
только [P1] или внесённые самими исправлениями (D-67). Решения — D-73 (пакет передачи, внутренние
материалы), D-74 (FQ01: N = 104, сезонность из истории).
U — `tests/unit/`, I — `tests/integration/`.

Эта порция — только `app/`, `tools/handover/`, `tools/codex_review.ps1` (правила снимка),
инструкции пользователей и администратора, `docs/analysis/2026-12-04-fq01.md`, D-74 и их тесты.
Production-состав, сервер, копии и CI — порция 1, их не разбирай.

| # | Находка | Исправление | Тест |
|---|---|---|---|
| 1 | Пакет передачи раскрывает внутренние оценки часов | Тест держит синтетическую формулировку оценки, не реальную; проверяются **все** передаваемые текстовые файлы, не только документы | U `test_handover.py::test_handed_over_files_carry_no_hour_estimate` |
| 2 | Упаковщик пропускает `var/fq01.md` | `DENY`: `(^|/)var/` — в упаковщике и в `tools/codex_review.ps1` | U `::test_forbidden_paths` (`var/fq01.md`, `var/handover/x.zip`), `::test_rules_match_the_review_snapshot` |
| 3 | Исключение для синтетических таблиц пропускает дампы | `ALWAYS_DENY` по расширению (`dump`, `db`, `sqlite`, `bak`, ключи и т. п.) действует и под `tests/fixtures/synthetic/`; так же в `codex_review.ps1` | U `::test_forbidden_paths` (`synthetic/snapshot.dump`, `x.sqlite`), `::test_rules_match_the_review_snapshot` |
| 4 | Форма доступа копирует одноразовый токен в `sessionStorage` | `forms.js`: место не сохраняется для форм с `data-keep-place="off"` (все формы входа и доступа), действий `/access`, `login`, `account` и страниц под `/access/` | U `test_web_forms.py::test_only_a_posted_form_keeps_the_place` |
| 5 | Инструкция администратора оставляет N = 52 вопреки D-74 | `docs/guides/platform-admin.md` §5.1 шаг 8: задать N = 104 и проверить действующее значение; в коде по умолчанию 52 (ручные расчёты тестов) — D-74 | — (документ) |
| 6 | FQ01 показывает случаи и пишет, что их не будет | `quality.setup_gaps` и `report`: при части случаев — `gaps_partial`, без случаев — `gaps` | I `test_supply_planner_quality.py::test_missing_setup_and_built_cases_do_not_contradict` |
| 7 | Выводы FQ01 шире результатов | `docs/analysis/2026-12-04-fq01.md` и D-74: на 13 и 26 неделях прогноз выше факта, на 4 и 8 — ниже; покрытие недопрогноза резервом FQ01 не проверяет | — (документы) |
| 8 | Карточка SKU показывает часть дат в ISO | `sp_card.html`: ранний приход, конец периода, шаги расчёта — фильтр `day` | I `test_supply_planner_card.py::test_sp01_an_override_recalculates_the_pair_in_the_same_response` (в сводке нет дат ISO) |
| 9 | Введённая дата молча снимает ETA контейнера | `forms.js` `toIso`: год — ровно четыре цифры, от 1900; иначе поле ошибочно, а не пусто | U `test_web_forms.py::test_dates_convert_both_ways` (год 0206, 1900-01-01) |
| 10 | Тесты из переданного ZIP падают | Тесты, которым нужен репозиторий (`codex_review.ps1`, Git), помечены `in_repository` и вне него пропускаются | U `test_handover.py` (маркер) |
| 11 | [P2] Плавная прокрутка уводит сообщение | `scrollTo({behavior: "instant"})` | U `test_web_forms.py::test_the_answer_opens_where_the_form_was` |
| 12 | [P2] Клиентская и внутренняя сборки перезаписывают друг друга | Внутренняя сборка — с суффиксом `-internal` | U `test_handover.py::test_the_package_of_head_is_clean_and_reproducible` |
| 13 | [P2] Разные SHA-256 архива на Windows и Linux | `ZipInfo.create_system = 3` у каждой записи | то же |
