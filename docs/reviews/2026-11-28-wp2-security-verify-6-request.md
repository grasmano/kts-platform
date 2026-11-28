# Фокус проверочного ревью WP2, цикл 6 (безопасность)

Проверяются находки из `docs/reviews/2026-11-28-wp2-security-verify-5.md`: 3 [P1], 1 [P2]. База
сравнения — `9ffbe4f` (весь WP2). Тесты — `tests/unit/test_files.py` (раздел «verification
cycle 4», дополнен) и `tests/integration/test_wp2_verify.py` (раздел «verification cycle 5»).

## [P1]
1. **Части, которые openpyxl читает целиком.**
   - Где: `files._load_book` — от лимита 5 МБ освобождены только обычные листы (они читаются
     потоком и считаются) и таблица общих строк (у неё свой лимит). Любой другой член архива
     ограничен до свойств, темы, стилей и листов, независимо от имени и расширения: стили,
     свойства, тема, лист диаграмм с рисунками, диаграммами и изображениями.
   - Тесты:
     - `test_a_chartsheet_is_bounded_like_any_part_read_whole` — лист диаграмм больше лимита
       отклоняется до `read_properties` и до `read_worksheets`;
     - `test_each_limit_is_checked_before_its_load_step_starts` — случай с изображением
       `xl/media/image1.png`.
2. **Подсчёт без дерева.**
   - Где: `files._count_elements` — счётчик на SAX (`defusedxml.sax`, `ContentHandler`): дерево
     не строится, память не растёт с числом элементов. Им считаются и строки листов, и общие
     строки.
   - Тест: `test_counting_elements_keeps_memory_flat` — одна общая строка с 500 000 дочерних
     элементов: пиковая память подсчёта (`tracemalloc`) меньше 5 МБ.
3. **Порядок отказа для каждого этапа.**
   - Тест: `test_each_limit_is_checked_before_its_load_step_starts`. Для каждого лимита
     увеличивается одна часть (остальные меньше лимита — это проверяет контроль под тем же
     лимитом), а шаги загрузки с указанного по `read_worksheets` и `apply_stylesheet`
     подменены и роняют тест, если начались:
     - число и размер общих строк — до `read_strings`;
     - книга и её связи — до `read_strings`;
     - `xl/styles.xml`, `docProps/core.xml`, изображение — до `read_properties`.

     Плюс `test_too_many_sheets_are_refused_before_the_stylesheet_is_loaded` — до
     `read_properties`.
   - Проверено мутациями — каждая роняет тест:
     - проверка общих строк после `read_strings`;
     - без проверки связей книги;
     - лист диаграмм освобождён от лимита.

## [P2]
1. **64-битные ID в блокировке ссылок.**
   - Где: `service.lock_user_links` — одноаргументный `pg_advisory_xact_lock(bigint)`; ключ —
     64 бита SHA-256 от пространства имён и ID (как у квоты по IP).
   - Тест: `test_the_link_lock_takes_the_full_bigint_id_range` — ID 1, 2³¹ и 2⁶³−1.

## Наблюдение (не находка)
openpyxl 3.1.5 падает на листе диаграмм без файла связей (`rels = []`, затем `rels.find`).
Такой файл получает `NOT_A_WORKBOOK`; в тесте у листа диаграмм есть пустой файл связей.

## Проверки
`tools/check.ps1` зелёный: 284 теста, ruff, mypy strict, import-linter, pip-audit, gitleaks.
