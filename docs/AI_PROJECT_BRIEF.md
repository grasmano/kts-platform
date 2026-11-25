# KTS Platform — AI Project Brief

## Цель
Создать единую внутреннюю веб-платформу KTS на Zone VPS с общей авторизацией, правами, настройками и безопасностью.

V1 включает:
1. Supply Planner.
2. Перенос существующего Logistics Invoice Audit в общую платформу.

Pricing сейчас НЕ входит в V1; он только учитывается архитектурно как будущий независимый модуль.

## Согласованный scope
Ориентир V1: около 95 часов.

Это предварительная оценка, а не жёсткий функциональный лимит. Нельзя автоматически вырезать согласованные функции ради часов. При существенном превышении оценка пересматривается отдельно.

## Приоритеты
1. Безопасность.
2. Корректность расчётов и бизнес-логики.
3. Надёжность Erply-интеграции и данных.
4. Удобство и минимум ручных действий.
5. Красота/wow-эффект — только после первых четырёх пунктов.

## Must-have V1

### Общая платформа
- пользователи и роли;
- права по модулям и действиям;
- RU / EN;
- light / dark;
- Settings;
- история критичных действий;
- фиксация технических ошибок;
- защищённые secrets;
- 2FA/TOTP;
- безопасные сессии, rate limiting, CSRF/XSS/SQLi protections;
- server-side validation;
- безопасная загрузка файлов.

### Logistics Invoice Audit
- перенос как модуль `logistics_audit`;
- не переписывать бизнес-логику без необходимости;
- сохранить паритет результата;
- старый репозиторий пока read-only/reference;
- regression/parity tests после переноса.

### Erply / Data
- Erply read-only;
- PostgreSQL;
- товары, склады, остатки, резервы, продажи, PO, ETA;
- защита от дублей;
- zero-stock SKU;
- last successful sync;
- stale-data warning.

Discovery уже подтвердил:
- Thermex — отдельный бренд;
- 46 Thermex products;
- supplier/manufacturer, weight, dimensions, purchase price, FIFO cost, reorderMultiple заполнены;
- ETA есть у проверенных открытых Thermex PO;
- warehouse mapping и received/open quantity требуют business confirmation.

### Supply Planner
Основная единица: SKU × warehouse × week.

Нужно:
- stock / reserved / available;
- sales history;
- manual plan для новых рынков;
- базовый forecast;
- seasonality;
- growth coefficient;
- incoming PO + ETA;
- projected stock;
- минимально необходимый резерв;
- lead time;
- factory calendars;
- stockout risk;
- рекомендация: что / сколько / когда заказать;
- manual override + immediate recalc.

### Purchase Plan / Orders / Containers
- grouping by factory / warehouse / timing;
- MOQ / reorderMultiple;
- basic container composition by urgency, qty, volume, weight, factory, warehouse, capacity;
- Edit / Add / Remove / Approve;
- approved order не меняется самовольно;
- basic statuses;
- ETA.

### Production
- Zone VPS III: 4 GB RAM, 2 vCPU, 50 GB NVMe;
- Ubuntu 24.04 LTS;
- HTTPS;
- firewall;
- SSH keys;
- Docker Compose;
- PostgreSQL not public;
- backups + restore test;
- logs/monitoring;
- security review before launch.

## Out of scope V1
- Pricing module;
- weekly automatic email reports;
- advanced shipment tracking;
- advanced/3D container optimization;
- full automatic model selection/backtesting as a user-facing module;
- stochastic optimization;
- financial optimization;
- freight optimization;
- advanced KPI dashboards;
- automatic PO creation in Erply;
- freight booking;
- payments.

Допустимые небольшие бонусы, если core стабилен:
- dashboard cards: risk SKU / next order deadline / incoming;
- один полезный chart: stock + forecast + incoming + reserve;
- “Почему система рекомендует этот заказ?”;
- Erply freshness indicator;
- simple Low / Base / High scenario.

## Главный критерий V1
Система должна надёжно отвечать:
“При текущих остатках, продажах/планах и уже заказанных поставках — когда и сколько нового товара заказать по каждому SKU и складу, чтобы минимизировать риск дефицита без лишнего избыточного запаса?”

## Source of truth
При конфликте:
1. Последний согласованный scope V1 (~95 h) и решения владельца проекта.
2. Этот файл.
3. SCOPE_V1.md / DECISIONS.md / ACCEPTANCE_V1.md.
4. Erply discovery.
5. Первое ТЗ и заметки встречи.
6. FULL_TZ — источник требований и будущих улучшений, но не автоматический обязательный scope V1.
7. Предложения Claude/Codex не меняют scope без явного решения владельца проекта.

## Важное правило
Не расширять и не сужать scope молча. Все изменения фиксировать в DECISIONS.md.
