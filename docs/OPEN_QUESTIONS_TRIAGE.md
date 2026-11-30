# KTS Platform — Open Questions Triage

Не все открытые вопросы нужно задавать KTS сейчас. Актуальный список с номерами Q-xx — раздел
«Открытые вопросы» в `DECISIONS.md`.

## Работа без ответов (D-60, решение владельца 30.11.2026)
- На ответы по всем вопросам не рассчитываем. Перечень вопросов KTS не отправлялся; владелец
  отправил общее напоминание о ранее обещанных материалах.
- Разработка идёт на имеющихся данных, discovery, обоих ТЗ и явно обозначенных допущениях. Каждое
  допущение — правило реестра со значением по умолчанию, которое клиент меняет настройкой (D-62).
- Классы данных: подтверждено, ручная настройка, допущение, нет данных (D-61). Недостающие
  критичные данные блокируют утверждение только затронутых рекомендаций и строк заказа, а не работу
  приложения.
- Вопросы хранятся внутри проекта. Владельцу вопрос задаётся, только когда без конкретного ответа
  текущий этап нельзя корректно продолжить.
- Материалы KTS при поступлении сначала разбираются самостоятельно: какие вопросы закрыты, какие
  допущения меняются, где противоречия; затем — краткий итог владельцу.

## Не блокируют старт
Можно начинать Platform Core, migration analysis, DB foundation и Erply sync без:
- окончательного warehouse mapping;
- Spain warehouse;
- factory calendars;
- Spain sales plan;
- точных container parameters;
- partial PO rule;
- sales document semantics.

## Снимают допущения Supply Planner calculations (разработку не останавливают)
1. Mapping Erply warehouses → planning roles.
2. Spain warehouse treatment.
3. SKU → factory mapping, если supplier/manufacturer недостаточно.
4. Что означает `reorderMultiple`: multiple, MOQ или другое.
5. Реальные MOQ, если отличаются.
6. Lead times по этапам.
7. Factory shutdown / holiday calendars.
8. Container types, max volume, max weight, restrictions.
9. Spain/new market initial sales plan.
10. Какие Erply sales document types считать demand.
11. Как считать received/open qty для partial PO.
12. Planning stock: physical или available after reserve.

## Нужны до production
- проверка прав и принадлежности существующей учётной записи Erply или замена её отдельным
  read-only technical user (D-59, Q-02); до этого разработка идёт под существующей;
- production domain/subdomain;
- реальные users/roles;
- 2FA/recovery policy;
- backup retention;
- кто получает security/ops alerts.

## Future / не блокирует V1
Не задавать сейчас без необходимости:
- Pricing formulas;
- B2B discount base;
- commission base;
- automatic PO write-back;
- advanced freight optimization;
- stochastic optimization;
- advanced KPI;
- weekly email reports;
- advanced tracking.

## Статусы вопросов
Каждый open question помечать:
- BLOCKER_NOW
- NEEDED_BEFORE_CALC_ENGINE — снимает допущение; не блокирует разработку и Gate 3 (D-60)
- NEEDED_BEFORE_PRODUCTION
- FUTURE
- RESOLVED

Claude/Codex не должны останавливать текущий work package из-за FUTURE или вопроса, который понадобится только на более позднем этапе.
