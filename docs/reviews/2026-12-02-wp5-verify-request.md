# Фокус проверочного ревью WP5

Проверяются находки основного ревью `docs/reviews/2026-12-02-wp5.md` (10 [P1], 3 [P2], 1 [P3]). По
правилу D-67 — только дифф исправлений (база `67a2042`, проверенное состояние) и только эти
находки; новые — лишь внесённые самим исправлением. Модель — `gpt-6.2-sol`, high. Миграции 0014 и
0015 исправлены на месте: dev-база на 0013, в production их нет.

| Находка | Исправление | Тест |
|---|---|---|
| [P1] Имя юрлица видно на `/catalog/reference` без `core.settings` | Имя убрано с экрана справочников; видно только на `/catalog/legal-entity` (`core.settings`) | `tests/integration/test_catalog_reference.py::test_the_planning_screen_does_not_show_the_legal_entity_name` |
| [P1] Имя юрлица перезаписывается, история и причина теряются | `catalog.legal_entity_name` — версии (имя, причина, автор, `valid_from`/`valid_to`, одна текущая); причина обязательна; журнал — факт и причина | `::test_the_legal_entity_name_is_versioned_and_bound_to_the_erply_account` |
| [P1] Юрлицо не привязано к аккаунту Erply | Версия имени хранит аккаунт, активный при изменении; при другом активном аккаунте экран предупреждает, что имя задано для другого аккаунта | там же (смена аккаунта 123456 → 654321) |
| [P1] Длина проверяется до удаления пробелов | Имена, причины, ограничения, «кто подтвердил» — `StringConstraints(strip_whitespace=True, …)`: пробелы удаляются до проверки длины (`app/core/web/forms.py` `TrimmedReason`, формы каталога и модуля); сервисы больше не обрезают сами | `test_catalog_reference.py::test_names_and_reasons_of_blanks_are_refused`; `test_supply_planner_reference.py::test_container_types_keep_exact_values` (имя и причина из пробелов), `::test_a_mapping_names_only_brands_and_suppliers_of_the_catalog` (имя из пробелов) |
| [P1] «Подтверждено» без автора и даты подтверждения | Общий `app/core/origin.py`: `confirmed_by` и `confirmed_on` отдельно от автора версии; оба обязательны, дата не позже сегодняшней (Europe/Tallinn), некорректная дата отклоняется; ручная настройка подтверждения не несёт. Колонки `confirmed_by`, `confirmed_on` вместо `confirmed_source` | `test_catalog_reference.py::test_confirmed_needs_who_confirmed_it_and_when`; `test_supply_planner_reference.py::test_container_types_keep_exact_values` |
| [P1] Бренды и поставщики не проверяются по каталогу | Перед сохранением — подмножество `catalog.read.brands/suppliers`, иначе 422 | `test_supply_planner_reference.py::test_a_mapping_names_only_brands_and_suppliers_of_the_catalog` |
| [P1] Типы документов: форма не принимает типы, которые хранит импорт | Тип в форме — строка до 32 символов, как в импорте; принимается только тип, который есть в данных (или уже классифицирован); документ без типа (`?`) — ошибка данных без формы и отдельная строка на экране качества | `test_catalog_reference.py::test_any_stored_type_is_classified_and_a_missing_type_is_a_data_error`, `::test_document_types_come_from_the_data_and_get_classes`; `test_supply_planner_data_quality.py::test_the_report_names_each_missing_parameter` (`untyped_lines`) |
| [P1] Расхождения резерва скрыты до настройки производителей | Фильтр убран: показываются все расхождения E12 | `test_supply_planner_data_quality.py::test_every_reserve_mismatch_is_shown_before_manufacturers_matter` |
| [P1] Габариты товара без данных упаковки — только «для сведения» | Новая категория «допущение»: `package_from_product` — габариты товара стоят за упаковку (Q-27, D-49); отдельно от «нет данных» и «для сведения» | `::test_the_report_names_each_missing_parameter` |
| [P1] Нет ограничения размера страницы | Серверная пагинация (`page`, `rpage`, не больше 200 строк), счётчики — по всем данным; номер страницы ≥ 1 | `::test_long_lists_are_paged_and_counts_stay_whole` |
| [P2] Нет ссылки на отчёт для роли просмотра | **Перенос в WP6** с записью в `HANDOFF.md`: навигация модуля появляется в WP6; ссылка в настройках открыла бы экран настроек просмотрщику (D-63), ядро не ссылается на модуль (D-06) | — |
| [P3] Ссылки «Исправить» видны без права администрирования | Показываются только при `supply_planner.admin` | `::test_the_screen_shows_issues_but_never_a_price`, `::test_long_lists_are_paged_and_counts_stay_whole` |
| [P2] Повторное создание при обновлении страницы | Создание склада, производителя, типа контейнера отвечает 303 на GET с уведомлением из белого списка | `test_catalog_reference.py::test_a_warehouse_without_erply_is_added_and_kept_apart`; `test_supply_planner_reference.py::test_a_creation_redirects_so_a_reload_does_not_repeat_it` |
| [P2] Замок не освобождается при сбое записи сведений о владельце | Запись сведений перенесена внутрь `try/finally`, который закрывает дескриптор | Разбор синтаксиса (0 ошибок); этот прогон ревью шёл под замком |

## Прогоны
`tools/check.ps1` — итог в журнале ревью.
