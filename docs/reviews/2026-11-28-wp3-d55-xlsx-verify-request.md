# Фокус проверочного ревью WP3: отложенные находки D-55 (ресурсы XLSX)

Проверяются три [P1] из `docs/reviews/2026-11-28-wp2-security-verify-7.md`, перенесённые в WP3
решением владельца (D-55): исправить и пройти ревью до первого маршрута загрузки. База сравнения —
`HEAD` (закрытие WP2); в диффе только `app/core/files.py` и `tests/unit/test_files.py`
(раздел «WP3, deferred from WP2 (D-55)»). Модель — `gpt-6.2-sol`, high (владелец, 28.11.2026:
ревью WP3, включая D-55, на Sol).

Сверено с исходниками openpyxl 3.1.5: `ExcelReader.read`, `read_chartsheet`,
`reader/drawings.find_images`, `packaging/relationship.get_dependents` и `get_rel`,
`reader/strings.read_string_table`, `WorkSheetParser.parse`, `WorkbookParser.parse`.

## [P1]
1. **Роли листов диаграмм и их зависимостей.**
   - Где: `files._load_book` и новая `files._chartsheet_parts`.
     - Члены, читаемые целиком из-за листов диаграмм: каждый лист диаграмм и всё, что достижимо
       от него по связям (`.rels`) любой глубины. Это рисунки, их диаграммы и картинки, связи
       диаграмм.
     - Пути разрешает `get_dependents` из openpyxl. Обход идёт по всем связям, не только по
       типам, которые читает openpyxl.
     - Эти члены входят в `read_whole` и получают `MAX_PART_BYTES`, даже если они также
       обычный лист или общие строки.
   - Тест: `test_a_part_a_chartsheet_reads_whole_is_bounded_in_its_other_roles`. Четыре случая:
     - лист объявлен ещё и листом диаграмм;
     - лист — рисунок листа диаграмм;
     - общие строки — рисунок листа диаграмм;
     - лист — диаграмма рисунка листа диаграмм.

     Контроль: та же увеличенная часть в одной своей потоковой роли проходит. Отказ — до
     `read_strings`.
2. **Лимит общих строк до `read_strings` по самой строгой роли.**
   - Где: `files._load_book`, новый порядок шагов.
     1. Сначала ограничиваются 5 МБ все `.rels` и часть книги.
     2. Затем `read_workbook`, затем вычисляются все роли, включая листы диаграмм.
     3. Затем лимиты всех членов, затем SAX-бюджет общих строк.
     4. Только затем `read_strings`.
   - Отличие от `ExcelReader.read`: книга читается до общих строк. Шаги независимы: строки
     передаются листам только в `read_worksheets`. Тест
     `test_the_stepwise_load_reads_what_load_workbook_reads` сверяет результат с
     `load_workbook`.
   - Тест: `test_shared_strings_at_a_part_read_whole_by_name_are_bounded_before_they_are_read`.
     Манифест называет таблицей общих строк `xl/styles.xml`, `xl/theme/theme1.xml`,
     `docProps/core.xml` или `docProps/app.xml`. Отказ — до `read_strings`. Контроль: увеличенные
     общие строки на обычном месте проходят.
   - В тестах порядок шагов `STEPS` изменён соответственно. Лимиты книги и `.rels` проверяются до
     `read_workbook`.
3. **`si` и `row` по полному имени.**
   - Где: `files._XmlBudget`, `files._check_xml_budget`.
     - SAX с `feature_namespaces`. Единица — `(SHEET_MAIN_NS, "si" | "row")`, как сравнивают
       openpyxl `read_string_table` и `WorkSheetParser.parse`.
     - Элемент с тем же локальным именем в другом пространстве имён считается обычным элементом:
       вне единиц или внутри текущей единицы.
     - Единица внутри единицы считается ещё одной единицей: openpyxl отдаёт её как ещё одну строку
       или ряд. Её элементы остаются в бюджете внешней единицы.
   - Тесты:
     - `test_openpyxl_takes_strings_and_rows_by_full_name_at_any_depth` — предпосылка, проверена
       на самом openpyxl;
     - `test_shared_strings_are_counted_by_their_full_name`;
     - `test_rows_are_counted_by_their_full_name`.

     Чужое пространство имён идёт в бюджет «вне единиц», вложенная единица — в число единиц.
     Отказ — до `read_strings` или до `read_properties`.

Проверено откатом: на прежнем `app/core/files.py` (`HEAD`) все 12 новых тестов с отказом падают,
тест-предпосылка проходит.

## Проверки
`tools/check.ps1` зелёный: 303 теста, ruff, mypy strict, import-linter, pip-audit, gitleaks.
