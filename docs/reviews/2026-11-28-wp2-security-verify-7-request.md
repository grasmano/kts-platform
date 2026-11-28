# Фокус проверочного ревью WP2, цикл 7 (безопасность)

Проверяются находки из `docs/reviews/2026-11-28-wp2-security-verify-6.md`: 3 [P1], все — ресурсы
при загрузке XLSX. База сравнения — `9ffbe4f` (весь WP2). Тесты — `tests/unit/test_files.py`
(раздел «verification cycle 6»).

Решение владельца (28.11.2026): это последний цикл проверочного ревью WP2. После него WP2
закрывается; оставшиеся находки по ресурсам XLSX переносятся в WP3 — их ревью в составе WP3,
до подключения первого маршрута загрузки (решение будет записано в `DECISIONS.md`). Находки
вне ресурсов XLSX по-прежнему блокируют WP2.

## [P1]
1. **Самый строгий лимит для части в нескольких ролях.**
   - Где: `files._load_book` — от лимита освобождается только член, который является лишь
     обычным листом. Любой член, читаемый целиком хотя бы в одной роли, ограничен 5 МБ:
     - части, которые openpyxl читает по фиксированному имени (`READ_WHOLE_BY_NAME` из
       `openpyxl.xml.constants`);
     - книга, её связи и любой `.rels`;
     - любой прочий член.

     Общие строки получают свой лимит, только если у части нет роли «читается целиком».
   - Тест: `test_a_member_in_two_roles_gets_the_strictest_limit` — цель листа указывает на
     `xl/styles.xml`; увеличенный файл стилей отклоняется до `read_properties`.
2. **Сложность XML общих строк до `read_strings`.**
   - Где: `files._XmlBudget` и `_check_xml_budget` (SAX, без дерева) — до `read_strings`:
     - число `si` не больше `MAX_SHARED_STRINGS`;
     - элементов внутри одного `si` не больше `MAX_ELEMENTS_PER_STRING` (10 000): openpyxl
       держит поддерево `si` до его конца;
     - элементов вне `si` не больше `MAX_ELEMENTS_OUTSIDE_STRINGS` (10 000): `iterparse`
       openpyxl их не освобождает.
   - Тест: `test_the_shared_strings_xml_is_bounded_before_they_are_read` — оба бюджета; отказ до
     `read_strings`.
3. **Сложность XML листа до его открытия.**
   - Где: `files._load_book` — бюджет каждого листа (по разу на объявление) проверяется до
     `read_properties` и, значит, до `read_worksheets`, где `ReadOnlyWorksheet` вызывает
     `parse_dimensions`:
     - физических `row` в сумме не больше `MAX_ROWS`;
     - элементов на строку не больше `MAX_ELEMENTS_PER_ROW` (100 000);
     - элементов вне строк, в том числе до `sheetData`, не больше `MAX_ELEMENTS_OUTSIDE_ROWS`
       (100 000).

     Прежний отдельный подсчёт физических строк после загрузки заменён этим.
   - Тест: `test_a_worksheet_is_bounded_before_openpyxl_opens_it` — все три бюджета; отказ до
     `read_properties`.

Проверено мутациями — каждая роняет тесты:
- освобождение листа от лимита при второй роли;
- снятие бюджетов общих строк;
- проверка листов после `read_worksheets`.

## Проверки
`tools/check.ps1` зелёный: 290 тестов, ruff, mypy strict, import-linter, pip-audit, gitleaks.
