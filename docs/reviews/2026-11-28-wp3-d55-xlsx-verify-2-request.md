# Фокус проверочного ревью WP3, D-55, цикл 2 (ресурсы XLSX)

Проверяется находка из `docs/reviews/2026-11-28-wp3-d55-xlsx-verify.md`: 1 [P1]. Три исходные
находки D-55 там закрыты (RESOLVED). Владелец разрешил цикл 2 (28.11.2026). База — `f338ce8`
(закрытие WP2; исправления закоммичены промежуточным коммитом). В диффе:
- `app/core/files.py`;
- `tests/unit/test_files.py`: разделы «WP3, deferred from WP2 (D-55)» и «WP3 D-55
  verification».

Модель — `gpt-6.2-sol`, high.

## [P1]
1. **Память при разрешении связей (`get_dependents`).** openpyxl строит полный путь на каждую
   связь `.rels`: папка исходной части плюс цель. Цена — число связей × длина имени. Тот же путь
   есть и в штатной загрузке (`.rels` книги, листов, листов диаграмм), а не только в обходе
   `_chartsheet_parts`.
   - Где:
     - `check_xlsx_upload`: имя любого члена ZIP не длиннее `MAX_NAME_CHARS` (255). Проверка
       идёт до любого разбора. Папка, к которой присоединяется цель, — часть имени файла `.rels`,
       значит, тоже не длиннее.
     - `_load_book`: у каждого `.rels` — кроме лимита 5 МБ ещё и SAX-бюджет элементов
       `MAX_ELEMENTS_PER_RELS` (10 000). Проверка идёт до `read_workbook`, то есть до первого
       `get_dependents`.
     - `_XmlBudget` без единицы (`None`): каждый элемент считается «вне единиц».
   - Тесты:
     - `test_a_member_name_over_the_limit_is_refused_before_anything_is_read` — 255 проходит,
       256 отклоняется до `read_workbook`;
     - `test_relationships_are_bounded_before_any_is_resolved` — `.rels` пакета, книги, листа
       диаграмм и его рисунка; отказ до `read_workbook`;
     - `test_resolving_relationships_at_the_limits_stays_small` — пик памяти `get_dependents`
       openpyxl на предельных значениях (самое длинное имя и 9 999 связей) меньше 16 МиБ.
       Замер: 7,8 МиБ. Для сравнения без лимитов: 5 МБ `.rels` — 71 МиБ при коротком пути и
       189 МиБ при папке в 1000 символов.

Проверено мутациями: снятие проверки длины имени роняет тест имени; снятие бюджета `.rels`
роняет все четыре случая бюджета.

## Проверки
`tools/check.ps1` зелёный: 309 тестов, ruff, mypy strict, import-linter, pip-audit, gitleaks.
