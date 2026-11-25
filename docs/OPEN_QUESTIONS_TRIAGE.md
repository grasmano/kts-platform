# KTS Platform — Open Questions Triage

Не все открытые вопросы нужно задавать KTS сейчас.

## Не блокируют старт
Можно начинать Platform Core, migration analysis, DB foundation и Erply sync без:
- окончательного warehouse mapping;
- Spain warehouse;
- factory calendars;
- Spain sales plan;
- точных container parameters;
- partial PO rule;
- sales document semantics.

## Нужны до финализации Supply Planner calculations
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
- отдельный read-only technical Erply user;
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
- NEEDED_BEFORE_CALC_ENGINE
- NEEDED_BEFORE_PRODUCTION
- FUTURE
- RESOLVED

Claude/Codex не должны останавливать текущий work package из-за FUTURE или вопроса, который понадобится только на более позднем этапе.
