# Схема данных — таблицы и колонки

Файл создан скриптом `tools/handover/schema_doc.py` из моделей SQLAlchemy. Вручную не правится:
после изменения моделей запустите скрипт. Тест не даст закоммитить устаревший файл. Смысл таблиц,
роли БД и правила хранения — `docs/DATA_SCHEMA.md`.

Обозначения в колонке «Ключ»: **PK** — первичный ключ, **U** — входит в уникальное ограничение
(номер ограничения в таблице), **→ схема.таблица.колонка** — внешний ключ.

## Схема `core`

### `core.app_user`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `login` | VARCHAR(64) | нет | U1 |
| `display_name` | VARCHAR(128) | нет |  |
| `password_hash` | VARCHAR(255) | да |  |
| `is_active` | BOOLEAN | нет |  |
| `totp_secret_enc` | TEXT | да |  |
| `totp_key_id` | VARCHAR(32) | да |  |
| `totp_last_step` | BIGINT | да |  |
| `failed_attempts` | INTEGER | нет |  |
| `locked_until` | TIMESTAMP WITH TIME ZONE | да |  |
| `last_login_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `last_login_ip` | VARCHAR(45) | да |  |
| `last_failed_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `failures_since_login` | INTEGER | нет |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `updated_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `core.audit_log`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `occurred_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `actor_user_id` | BIGINT | да |  |
| `actor_login` | VARCHAR(72) | нет |  |
| `module` | VARCHAR(32) | нет |  |
| `action` | VARCHAR(64) | нет |  |
| `object_type` | VARCHAR(32) | да |  |
| `object_id` | VARCHAR(64) | да |  |
| `outcome` | VARCHAR(8) | нет |  |
| `ip` | VARCHAR(45) | да |  |
| `request_id` | VARCHAR(32) | да |  |
| `details` | JSONB | нет |  |

### `core.auth_token`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `user_id` | BIGINT | нет | → core.app_user.id |
| `kind` | VARCHAR(16) | нет |  |
| `token_hash` | VARCHAR(64) | нет | U1 |
| `created_by_user_id` | BIGINT | да |  |
| `reason` | VARCHAR(256) | да |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `expires_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `used_at` | TIMESTAMP WITH TIME ZONE | да |  |

### `core.integration_credential`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `integration` | VARCHAR(32) | нет | U1,2 |
| `version` | INTEGER | нет | U2 |
| `status` | VARCHAR(16) | нет |  |
| `account` | VARCHAR(64) | нет |  |
| `username` | VARCHAR(128) | нет |  |
| `secret_enc` | TEXT | да |  |
| `key_id` | VARCHAR(32) | да |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(72) | нет |  |
| `checked_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `ended_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `rights_mark` | VARCHAR(16) | нет |  |
| `rights_marked_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `rights_marked_by_login` | VARCHAR(72) | да |  |

### `core.job_run`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `job_type` | VARCHAR(64) | нет | U1 |
| `params` | JSONB | нет | U1 |
| `status` | VARCHAR(16) | нет |  |
| `attempts` | INTEGER | нет |  |
| `requested_by` | VARCHAR(64) | нет |  |
| `queued_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `started_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `finished_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `error_code` | VARCHAR(8) | да |  |
| `error_step` | VARCHAR(64) | да |  |

### `core.login_attempt`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `ip` | VARCHAR(45) | нет |  |
| `at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `core.rate_event`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `scope` | VARCHAR(32) | нет |  |
| `subject` | VARCHAR(64) | нет |  |
| `at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `core.recovery_code`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `user_id` | BIGINT | нет | U1 → core.app_user.id |
| `code_hash` | VARCHAR(64) | нет | U1 |
| `used_at` | TIMESTAMP WITH TIME ZONE | да |  |

### `core.role`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `key` | VARCHAR(64) | нет | U1 |
| `module` | VARCHAR(32) | нет |  |

### `core.role_permission`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `role_id` | INTEGER | нет | PK → core.role.id |
| `permission` | VARCHAR(64) | нет | PK |

### `core.setting_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `key` | VARCHAR(64) | нет |  |
| `value` | JSONB | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(72) | нет |  |
| `comment` | VARCHAR(256) | да |  |

### `core.user_role`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `user_id` | BIGINT | нет | PK → core.app_user.id |
| `role_id` | INTEGER | нет | PK → core.role.id |

### `core.user_session`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `token_hash` | VARCHAR(64) | нет | U1 |
| `user_id` | BIGINT | нет | → core.app_user.id |
| `state` | VARCHAR(16) | нет |  |
| `csrf_token` | VARCHAR(64) | нет |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `last_seen_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `expires_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `mfa_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `revoked_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `ip` | VARCHAR(45) | да |  |
| `user_agent` | VARCHAR(256) | да |  |
| `pending_totp_enc` | TEXT | да |  |
| `pending_totp_key_id` | VARCHAR(32) | да |  |
| `previous_login_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `previous_login_ip` | VARCHAR(45) | да |  |
| `failures_before_login` | INTEGER | нет |  |

## Схема `catalog`

### `catalog.brand`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.document_type_class`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `document_source` | VARCHAR(16) | нет | U1 |
| `doc_type` | VARCHAR(32) | нет | U1 |
| `doc_class` | VARCHAR(16) | нет |  |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `id` | BIGINT | нет | PK |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `catalog.legal_entity`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `catalog.legal_entity_name`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `legal_entity_id` | BIGINT | нет | U1 → catalog.legal_entity.id |
| `name` | VARCHAR(256) | нет |  |
| `erply_account` | VARCHAR(16) | да |  |
| `id` | BIGINT | нет | PK |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `catalog.product`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `code` | VARCHAR(128) | да |  |
| `code2` | VARCHAR(128) | да |  |
| `code3` | VARCHAR(128) | да |  |
| `brand_external_id` | BIGINT | да |  |
| `group_external_id` | BIGINT | да |  |
| `category_external_id` | BIGINT | да |  |
| `supplier_external_id` | BIGINT | да |  |
| `manufacturer_name` | VARCHAR(256) | да |  |
| `status` | VARCHAR(32) | да |  |
| `active` | BOOLEAN | нет |  |
| `product_type` | VARCHAR(32) | да |  |
| `unit_name` | VARCHAR(32) | да |  |
| `net_weight` | NUMERIC(18, 6) | да |  |
| `gross_weight` | NUMERIC(18, 6) | да |  |
| `length` | NUMERIC(18, 6) | да |  |
| `width` | NUMERIC(18, 6) | да |  |
| `height` | NUMERIC(18, 6) | да |  |
| `volume` | NUMERIC(18, 6) | да |  |
| `purchase_price` | NUMERIC(18, 6) | да |  |
| `reorder_multiple` | NUMERIC(18, 6) | да |  |
| `packages` | JSONB | да |  |
| `erply_changed_at` | BIGINT | да |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.product_category`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `parent_external_id` | BIGINT | да |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.product_group`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `parent_external_id` | BIGINT | да |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.supplier`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.warehouse`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `code` | VARCHAR(64) | да |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `external_id` | BIGINT | нет | U1 |
| `name` | VARCHAR(256) | нет |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `missing_since` | TIMESTAMP WITH TIME ZONE | да |  |

### `catalog.warehouse_role`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `role` | VARCHAR(32) | нет |  |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `id` | BIGINT | нет | PK |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

## Схема `erply`

### `erply.account_state`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `account` | VARCHAR(16) | нет | PK |
| `quota_until` | TIMESTAMP WITH TIME ZONE | да |  |

### `erply.dataset_freshness`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `dataset` | VARCHAR(32) | нет | PK |
| `last_success_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `last_attempt_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `last_status` | VARCHAR(16) | да |  |
| `last_error_code` | VARCHAR(8) | да |  |
| `erply_since` | BIGINT | да |  |
| `last_full_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `last_finished_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `account` | VARCHAR(16) | да |  |

### `erply.pending_change`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `sync_run_id` | BIGINT | нет | → erply.sync_run.id |
| `kind` | VARCHAR(32) | нет |  |
| `target` | VARCHAR(32) | нет |  |
| `ids` | JSONB | нет |  |

### `erply.purchase_line`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `status` | VARCHAR(32) | да |  |
| `supplier_external_id` | BIGINT | да |  |
| `delivery_date` | DATE | да |  |
| `unit_cost` | NUMERIC(18, 6) | да |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `document_id` | BIGINT | нет | U1 |
| `stable_row_id` | BIGINT | нет | U1 |
| `doc_type` | VARCHAR(32) | нет |  |
| `doc_number` | VARCHAR(64) | да |  |
| `doc_date` | DATE | да |  |
| `warehouse_external_id` | BIGINT | да |  |
| `product_external_id` | BIGINT | да |  |
| `amount` | NUMERIC(18, 6) | нет |  |
| `confirmed` | BOOLEAN | да |  |
| `base_documents` | JSONB | нет |  |
| `erply_changed_at` | BIGINT | да |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `removed_at` | TIMESTAMP WITH TIME ZONE | да |  |

### `erply.raw_record`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `dataset` | VARCHAR(32) | нет | U1 |
| `source_key` | VARCHAR(64) | нет | U1 |
| `payload` | JSONB | нет |  |
| `payload_hash` | VARCHAR(64) | нет |  |
| `fetched_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `sync_run_id` | BIGINT | нет |  |

### `erply.sales_line`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `shipping_date` | DATE | да |  |
| `client_external_id` | BIGINT | да |  |
| `invoice_state` | VARCHAR(32) | да |  |
| `reserve_goods` | BOOLEAN | нет |  |
| `reserve_until` | DATE | да |  |
| `follow_up_documents` | JSONB | нет |  |
| `id` | BIGINT | нет | PK |
| `source_system` | VARCHAR(16) | нет | U1 |
| `document_id` | BIGINT | нет | U1 |
| `stable_row_id` | BIGINT | нет | U1 |
| `doc_type` | VARCHAR(32) | нет |  |
| `doc_number` | VARCHAR(64) | да |  |
| `doc_date` | DATE | да |  |
| `warehouse_external_id` | BIGINT | да |  |
| `product_external_id` | BIGINT | да |  |
| `amount` | NUMERIC(18, 6) | нет |  |
| `confirmed` | BOOLEAN | да |  |
| `base_documents` | JSONB | нет |  |
| `erply_changed_at` | BIGINT | да |  |
| `synced_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `removed_at` | TIMESTAMP WITH TIME ZONE | да |  |

### `erply.stock_history`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `product_id` | BIGINT | нет | → catalog.product.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `physical` | NUMERIC(18, 6) | нет |  |
| `reserved` | NUMERIC(18, 6) | нет |  |
| `reconstructed_zero` | BOOLEAN | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |

### `erply.stock_state`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `product_id` | BIGINT | нет | PK → catalog.product.id |
| `warehouse_id` | BIGINT | нет | PK → catalog.warehouse.id |
| `physical` | NUMERIC(18, 6) | нет |  |
| `reserved` | NUMERIC(18, 6) | нет |  |
| `available` | NUMERIC(18, 6) | нет |  |
| `reconstructed_zero` | BOOLEAN | нет |  |
| `changed_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `checked_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `erply.sync_error`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `sync_run_id` | BIGINT | нет | → erply.sync_run.id |
| `step` | VARCHAR(64) | нет |  |
| `record_key` | VARCHAR(64) | нет |  |
| `code` | VARCHAR(32) | нет |  |
| `at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `erply.sync_run`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `dataset` | VARCHAR(32) | нет |  |
| `mode` | VARCHAR(16) | нет |  |
| `status` | VARCHAR(16) | нет |  |
| `started_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `finished_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `step` | VARCHAR(64) | да |  |
| `error_code` | VARCHAR(8) | да |  |
| `counts` | JSONB | нет |  |
| `cursor` | JSONB | нет |  |
| `account` | VARCHAR(16) | да |  |

## Схема `supply_planner`

### `supply_planner.allocation`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `document_id` | BIGINT | нет | U1 |
| `stable_row_id` | BIGINT | нет | U1 |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.allocation_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `allocation_id` | BIGINT | нет | U1 → supply_planner.allocation.id |
| `parts` | JSONB | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.business_rule`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `code` | VARCHAR(32) | нет | U1 |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.business_rule_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `business_rule_id` | BIGINT | нет | U1 → supply_planner.business_rule.id |
| `value` | VARCHAR(32) | нет |  |
| `status` | VARCHAR(16) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.confirmed_need`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.confirmed_need_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `confirmed_need_id` | BIGINT | нет | U1 → supply_planner.confirmed_need.id |
| `product_id` | BIGINT | нет | → catalog.product.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `week` | DATE | нет |  |
| `quantity` | NUMERIC(18, 6) | нет |  |
| `source` | VARCHAR(128) | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.container_type`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.container_type_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `container_type_id` | BIGINT | нет | U1 → supply_planner.container_type.id |
| `name` | VARCHAR(64) | нет |  |
| `volume_m3` | NUMERIC(10, 3) | нет |  |
| `max_weight_kg` | NUMERIC(10, 1) | нет |  |
| `constraints` | VARCHAR(256) | да |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.exchange_rate`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `currency` | VARCHAR(3) | нет | U1 |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.exchange_rate_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `exchange_rate_id` | BIGINT | нет | U1 → supply_planner.exchange_rate.id |
| `eur_per_unit` | NUMERIC(18, 8) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.factory`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.factory_calendar_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `factory_id` | BIGINT | нет | U1 → supply_planner.factory.id |
| `weekdays` | JSONB | нет |  |
| `closures` | JSONB | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.factory_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `factory_id` | BIGINT | нет | U1 → supply_planner.factory.id |
| `manufacturer_id` | BIGINT | нет | → supply_planner.manufacturer.id |
| `name` | VARCHAR(128) | нет |  |
| `default_moq` | NUMERIC(18, 6) | да |  |
| `default_multiple` | NUMERIC(18, 6) | да |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.form_submission`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `token` | VARCHAR(64) | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.freight_rate`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.freight_rate_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `freight_rate_id` | BIGINT | нет | U1 → supply_planner.freight_rate.id |
| `route_id` | BIGINT | нет | → supply_planner.route.id |
| `container_type_id` | BIGINT | нет | → supply_planner.container_type.id |
| `period_start` | DATE | нет |  |
| `period_end` | DATE | да |  |
| `amount` | NUMERIC(18, 2) | нет |  |
| `currency` | VARCHAR(3) | нет |  |
| `includes` | VARCHAR(256) | да |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.holding_rate`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.holding_rate_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `holding_rate_id` | BIGINT | нет | U1 → supply_planner.holding_rate.id |
| `percent_a_year` | NUMERIC(7, 3) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.manual_inbound`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.manual_inbound_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `manual_inbound_id` | BIGINT | нет | U1 → supply_planner.manual_inbound.id |
| `product_id` | BIGINT | нет | → catalog.product.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `day` | DATE | нет |  |
| `quantity` | NUMERIC(18, 6) | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.manual_plan`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.manual_plan_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `manual_plan_id` | BIGINT | нет | U1 → supply_planner.manual_plan.id |
| `weeks` | JSONB | нет |  |
| `tool` | VARCHAR(16) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.manual_stock`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.manual_stock_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `manual_stock_id` | BIGINT | нет | U1 → supply_planner.manual_stock.id |
| `counted_on` | DATE | нет |  |
| `physical` | NUMERIC(18, 6) | нет |  |
| `reserved` | NUMERIC(18, 6) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.manufacturer`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.manufacturer_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `manufacturer_id` | BIGINT | нет | U1 → supply_planner.manufacturer.id |
| `name` | VARCHAR(128) | нет |  |
| `in_module` | BOOLEAN | нет |  |
| `brand_external_ids` | JSONB | нет |  |
| `supplier_external_ids` | JSONB | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.need_link`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.need_link_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `need_link_id` | BIGINT | нет | U2 → supply_planner.need_link.id |
| `confirmed_need_id` | BIGINT | нет | → supply_planner.confirmed_need.id |
| `document_id` | BIGINT | нет | U1 |
| `stable_row_id` | BIGINT | нет | U1 |
| `quantity` | NUMERIC(18, 6) | нет |  |
| `is_sale` | BOOLEAN | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.outage`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.outage_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `outage_id` | BIGINT | нет | U1 → supply_planner.outage.id |
| `product_id` | BIGINT | нет | → catalog.product.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `period_start` | DATE | нет |  |
| `period_end` | DATE | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.override`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.override_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `override_id` | BIGINT | нет | U1 → supply_planner.override.id |
| `product_id` | BIGINT | нет | → catalog.product.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `first_week` | DATE | нет |  |
| `last_week` | DATE | нет |  |
| `kind` | VARCHAR(8) | нет |  |
| `amount` | NUMERIC(18, 6) | нет |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.planning_result`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `run_id` | BIGINT | нет | U1 → supply_planner.planning_run.id |
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `inputs` | JSONB | нет |  |
| `inputs_hash` | VARCHAR(64) | нет |  |
| `result` | JSONB | нет |  |
| `result_hash` | VARCHAR(64) | нет |  |
| `risk_week` | DATE | да |  |
| `deadline` | DATE | да |  |
| `quantity` | NUMERIC(18, 6) | нет |  |
| `flags` | JSONB | нет |  |
| `changes` | JSONB | нет |  |

### `supply_planner.planning_run`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `trigger` | VARCHAR(32) | нет |  |
| `as_of` | DATE | нет |  |
| `first_week` | DATE | нет |  |
| `algorithm` | VARCHAR(16) | нет |  |
| `started_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `finished_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `status` | VARCHAR(16) | нет |  |
| `data_time` | TIMESTAMP WITH TIME ZONE | да |  |
| `stale` | BOOLEAN | нет |  |
| `settings` | JSONB | нет |  |
| `rules` | JSONB | нет |  |
| `pairs` | INTEGER | нет |  |
| `inputs_hash` | VARCHAR(64) | да |  |
| `results_hash` | VARCHAR(64) | да |  |
| `error` | VARCHAR(64) | да |  |

### `supply_planner.port`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.port_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `port_id` | BIGINT | нет | U1 → supply_planner.port.id |
| `name` | VARCHAR(128) | нет |  |
| `code` | VARCHAR(16) | да |  |
| `active` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.recalc_request`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `scope` | JSONB | нет |  |
| `cause` | VARCHAR(32) | нет |  |
| `requested_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `requested_by_login` | VARCHAR(64) | нет |  |
| `started_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `done_at` | TIMESTAMP WITH TIME ZONE | да |  |
| `run_id` | BIGINT | да | → supply_planner.planning_run.id |

### `supply_planner.route`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.route_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `route_id` | BIGINT | нет | U2 → supply_planner.route.id |
| `factory_id` | BIGINT | нет | U1 → supply_planner.factory.id |
| `port_from_id` | BIGINT | нет | → supply_planner.port.id |
| `port_to_id` | BIGINT | нет | → supply_planner.port.id |
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `name` | VARCHAR(128) | нет |  |
| `is_default` | BOOLEAN | нет |  |
| `active` | BOOLEAN | нет |  |
| `preparation_days` | INTEGER | да |  |
| `production_days` | INTEGER | да |  |
| `to_port_days` | INTEGER | да |  |
| `sea_days` | INTEGER | да |  |
| `port_customs_days` | INTEGER | да |  |
| `to_warehouse_days` | INTEGER | да |  |
| `receiving_days` | INTEGER | да |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.sales_line_mark`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `document_id` | BIGINT | нет | U1 |
| `stable_row_id` | BIGINT | нет | U1 |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.sales_line_mark_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `sales_line_mark_id` | BIGINT | нет | U1 → supply_planner.sales_line_mark.id |
| `one_off` | BOOLEAN | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.sku`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.sku_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `sku_id` | BIGINT | нет | U1 → supply_planner.sku.id |
| `factory_id` | BIGINT | да | → supply_planner.factory.id |
| `purchase_price` | NUMERIC(18, 6) | да |  |
| `currency` | VARCHAR(3) | да |  |
| `moq` | NUMERIC(18, 6) | да |  |
| `order_multiple` | NUMERIC(18, 6) | да |  |
| `pack_volume_m3` | NUMERIC(12, 6) | да |  |
| `pack_weight_kg` | NUMERIC(12, 3) | да |  |
| `analog_product_id` | BIGINT | да | → catalog.product.id |
| `analog_coefficient` | NUMERIC(8, 4) | да |  |
| `lifecycle` | VARCHAR(16) | нет |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.sku_warehouse`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `warehouse_id` | BIGINT | нет | U1 → catalog.warehouse.id |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.sku_warehouse_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `sku_warehouse_id` | BIGINT | нет | U1 → supply_planner.sku_warehouse.id |
| `sales_start` | DATE | да |  |
| `reserve_kind` | VARCHAR(8) | да |  |
| `reserve_value` | NUMERIC(18, 6) | да |  |
| `growth_pct` | NUMERIC(8, 3) | да |  |
| `seasonality` | JSONB | да |  |
| `blend_weight` | NUMERIC(5, 4) | да |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

### `supply_planner.supply_order`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `factory_id` | BIGINT | нет | → supply_planner.factory.id |
| `warehouse_id` | BIGINT | нет | → catalog.warehouse.id |
| `order_week` | DATE | нет |  |
| `id` | BIGINT | нет | PK |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `supply_planner.supply_order_container`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `version_id` | BIGINT | нет | U1 → supply_planner.supply_order_version.id |
| `position` | INTEGER | нет | U1 |
| `volume` | NUMERIC(18, 6) | нет |  |
| `weight` | NUMERIC(18, 3) | нет |  |
| `volume_cap` | NUMERIC(18, 6) | нет |  |
| `weight_cap` | NUMERIC(18, 3) | нет |  |
| `eta` | DATE | да |  |
| `parts` | JSONB | нет |  |

### `supply_planner.supply_order_line`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | BIGINT | нет | PK |
| `version_id` | BIGINT | нет | U1 → supply_planner.supply_order_version.id |
| `position` | INTEGER | нет |  |
| `product_id` | BIGINT | нет | U1 → catalog.product.id |
| `quantity` | NUMERIC(18, 6) | нет |  |
| `needed` | NUMERIC(18, 6) | да |  |
| `recommended` | NUMERIC(18, 6) | да |  |
| `unavoidable` | NUMERIC(18, 6) | нет |  |
| `result_id` | BIGINT | да | → supply_planner.planning_result.id |
| `po_document_id` | BIGINT | да |  |
| `po_stable_row_id` | BIGINT | да |  |

### `supply_planner.supply_order_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `order_id` | BIGINT | нет | U1 → supply_planner.supply_order.id |
| `action` | VARCHAR(32) | нет |  |
| `status` | VARCHAR(16) | нет |  |
| `container_type_id` | BIGINT | да | → supply_planner.container_type.id |
| `route_id` | BIGINT | да | → supply_planner.route.id |
| `eta` | DATE | да |  |
| `container_count` | INTEGER | да |  |
| `id` | BIGINT | нет | PK |
| `origin` | VARCHAR(16) | нет |  |
| `confirmed_by` | VARCHAR(128) | да |  |
| `confirmed_on` | DATE | да |  |
| `reason` | VARCHAR(256) | нет |  |
| `valid_from` | TIMESTAMP WITH TIME ZONE | нет |  |
| `valid_to` | TIMESTAMP WITH TIME ZONE | да |  |
| `created_by_user_id` | BIGINT | да |  |
| `created_by_login` | VARCHAR(64) | нет |  |

## Схема `logistics_audit`

### `logistics_audit.analysis_input`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `analysis_run_id` | INTEGER | нет | PK → logistics_audit.analysis_run.id |
| `import_file_id` | INTEGER | нет | PK → logistics_audit.import_file.id |

### `logistics_audit.analysis_invoice`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `analysis_run_id` | INTEGER | нет | PK → logistics_audit.analysis_run.id |
| `invoice_no` | VARCHAR(64) | нет | PK |

### `logistics_audit.analysis_run`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет | U1 |
| `performed_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `actor` | VARCHAR(128) | нет |  |
| `is_reference` | BOOLEAN | нет |  |

### `logistics_audit.analysis_tariff_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `analysis_run_id` | INTEGER | нет | PK → logistics_audit.analysis_run.id |
| `tariff_version_id` | INTEGER | нет | PK → logistics_audit.tariff_version.id |

### `logistics_audit.audit_result`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `analysis_run_id` | INTEGER | нет | U1,2 → logistics_audit.analysis_run.id |
| `shipment_id` | INTEGER | нет | U2 → logistics_audit.shipment.id |
| `rule` | VARCHAR(32) | нет | U1,2 |
| `status` | VARCHAR(32) | нет |  |
| `reason` | VARCHAR(64) | нет |  |
| `expected` | NUMERIC(18, 6) | да |  |
| `actual` | NUMERIC(18, 6) | да |  |
| `difference` | NUMERIC(18, 6) | да |  |
| `params` | JSON | нет |  |
| `weight_profile_id` | INTEGER | да | → logistics_audit.weight_profile.id |
| `order_row_id` | INTEGER | да | → logistics_audit.order_row.id |
| `product_id` | INTEGER | да | → logistics_audit.product.id |
| `tariff_version_id` | INTEGER | да | → logistics_audit.tariff_version.id |
| `charge_line_id` | INTEGER | да | U1 → logistics_audit.charge_line.id |
| `exchange_rate_id` | INTEGER | да | → logistics_audit.exchange_rate.id |
| `surcharge_rate_id` | INTEGER | да | → logistics_audit.surcharge_rate.id |

### `logistics_audit.charge_line`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `shipment_id` | INTEGER | нет | → logistics_audit.shipment.id |
| `charge_type` | VARCHAR(128) | нет |  |
| `raw_description` | VARCHAR(255) | нет |  |
| `source_consignment_no` | VARCHAR(64) | да |  |
| `scope` | VARCHAR(16) | нет |  |
| `is_header` | BOOLEAN | нет |  |
| `is_known` | BOOLEAN | нет |  |
| `amount` | NUMERIC(12, 2) | нет |  |
| `currency` | VARCHAR(3) | нет |  |
| `source_row` | INTEGER | нет |  |

### `logistics_audit.exchange_rate`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `currency` | VARCHAR(3) | нет | U1 |
| `effective_date` | DATE | нет | U1 |
| `mid` | NUMERIC(12, 6) | нет |  |
| `table_no` | VARCHAR(32) | нет |  |
| `rate_file_id` | INTEGER | нет | → logistics_audit.rate_file.id |

### `logistics_audit.import_file`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `source_type` | VARCHAR(32) | нет |  |
| `carrier` | VARCHAR(32) | нет |  |
| `original_name` | VARCHAR(255) | нет |  |
| `sha256` | VARCHAR(64) | нет | U1 |
| `size_bytes` | INTEGER | нет |  |
| `status` | VARCHAR(32) | нет |  |
| `imported_at` | TIMESTAMP WITH TIME ZONE | нет |  |
| `row_count` | INTEGER | нет |  |
| `shipment_count` | INTEGER | нет |  |
| `unknown_charge_count` | INTEGER | нет |  |
| `duplicate_of_id` | INTEGER | да | → logistics_audit.import_file.id |
| `file_date` | DATE | да |  |
| `file_date_source` | VARCHAR(16) | да |  |
| `product_count` | INTEGER | нет |  |
| `skipped_row_count` | INTEGER | нет |  |

### `logistics_audit.money_tolerance`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет | U1,2 |
| `charge_type` | VARCHAR(128) | да | U2 |
| `percent` | NUMERIC(7, 4) | нет |  |
| `absolute` | NUMERIC(12, 2) | нет |  |
| `updated_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.order_row`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `import_file_id` | INTEGER | нет | → logistics_audit.import_file.id |
| `carrier` | VARCHAR(32) | да |  |
| `customer_ref` | VARCHAR(128) | да |  |
| `sku` | VARCHAR(128) | да |  |
| `ean` | VARCHAR(32) | да |  |
| `destination_country` | VARCHAR(2) | да |  |
| `postal_code` | VARCHAR(16) | да |  |
| `service_kind` | VARCHAR(16) | нет |  |
| `parcel_weight` | NUMERIC(12, 6) | да |  |
| `length_cm` | NUMERIC(12, 6) | да |  |
| `width_cm` | NUMERIC(12, 6) | да |  |
| `height_cm` | NUMERIC(12, 6) | да |  |
| `dpd_guarantee` | BOOLEAN | да |  |
| `source_row` | INTEGER | нет |  |

### `logistics_audit.product`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `import_file_id` | INTEGER | нет | U1 → logistics_audit.import_file.id |
| `article_number` | VARCHAR(128) | нет | U1 |
| `ean` | VARCHAR(32) | да |  |
| `length_cm` | NUMERIC(12, 6) | да |  |
| `width_cm` | NUMERIC(12, 6) | да |  |
| `height_cm` | NUMERIC(12, 6) | да |  |
| `gross_weight` | NUMERIC(12, 6) | да |  |
| `book_volumetric_weight` | NUMERIC(12, 6) | да |  |
| `volumetric_matches_book` | BOOLEAN | да |  |
| `implausible_dimensions` | BOOLEAN | нет |  |
| `source_row` | INTEGER | нет |  |

### `logistics_audit.rate_file`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `table` | VARCHAR(1) | нет |  |
| `currency` | VARCHAR(3) | нет |  |
| `first_day` | DATE | нет |  |
| `last_day` | DATE | нет |  |
| `source_name` | VARCHAR(255) | нет |  |
| `sha256` | VARCHAR(64) | нет | U1 |
| `loaded_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.shipment`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `import_file_id` | INTEGER | нет | U1 → logistics_audit.import_file.id |
| `carrier` | VARCHAR(32) | нет |  |
| `invoice_no` | VARCHAR(64) | нет |  |
| `consignment_no` | VARCHAR(64) | нет | U1 |
| `primary_consignment_no` | VARCHAR(64) | да |  |
| `client_id` | VARCHAR(32) | да |  |
| `payer_no` | VARCHAR(32) | да |  |
| `service_date` | DATE | да |  |
| `sending_date` | DATE | да |  |
| `origin_country` | VARCHAR(2) | да |  |
| `destination_country` | VARCHAR(2) | да |  |
| `service_kind` | VARCHAR(16) | нет |  |
| `row_kind` | VARCHAR(32) | нет |  |
| `dpd_weight` | NUMERIC(12, 6) | да |  |
| `parcel_count` | INTEGER | нет |  |
| `header_price` | NUMERIC(12, 2) | нет |  |
| `total_price` | NUMERIC(12, 2) | нет |  |
| `customer_ref` | VARCHAR(128) | да |  |
| `sku_token` | VARCHAR(128) | да |  |
| `content` | VARCHAR(255) | да |  |
| `source_row` | INTEGER | нет |  |

### `logistics_audit.stored_setting`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `key` | VARCHAR(64) | нет | PK |
| `value` | VARCHAR(1024) | нет |  |
| `updated_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.surcharge_rate`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет |  |
| `service_kind` | VARCHAR(16) | нет |  |
| `charge_type` | VARCHAR(128) | нет |  |
| `valid_from` | DATE | нет |  |
| `valid_to` | DATE | нет |  |
| `basis` | VARCHAR(16) | нет |  |
| `amount` | NUMERIC(12, 2) | нет |  |
| `currency` | VARCHAR(3) | нет |  |
| `source` | VARCHAR(255) | нет |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.tariff_rule`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `tariff_version_id` | INTEGER | нет | → logistics_audit.tariff_version.id |
| `charge_type` | VARCHAR(128) | нет |  |
| `basis` | VARCHAR(16) | нет |  |
| `scope` | VARCHAR(16) | нет |  |
| `weight_from` | NUMERIC(12, 6) | да |  |
| `weight_to` | NUMERIC(12, 6) | да |  |
| `base_price` | NUMERIC(12, 2) | да |  |
| `discount_percent` | NUMERIC(7, 4) | нет |  |
| `list_price` | NUMERIC(12, 2) | нет |  |
| `currency` | VARCHAR(3) | нет |  |
| `country` | VARCHAR(2) | да |  |
| `source_row` | INTEGER | нет |  |

### `logistics_audit.tariff_version`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет | U1,2 |
| `service_kind` | VARCHAR(16) | нет | U1,2 |
| `label` | VARCHAR(64) | нет | U1 |
| `valid_from` | DATE | нет | U2 |
| `status` | VARCHAR(16) | нет |  |
| `format_version` | INTEGER | нет |  |
| `rounding` | VARCHAR(16) | нет |  |
| `source_name` | VARCHAR(255) | нет |  |
| `source_sha256` | VARCHAR(64) | нет |  |
| `prepared_by` | VARCHAR(128) | нет |  |
| `prepared_on` | DATE | нет |  |
| `csv_sha256` | VARCHAR(64) | нет | U3 |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.weight_profile`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет | U1,2 |
| `service_kind` | VARCHAR(16) | нет | U1,2 |
| `volumetric_divisor` | INTEGER | нет |  |
| `chargeable_rule` | VARCHAR(32) | нет |  |
| `valid_from` | DATE | да | U2 |
| `parcel_limit_kg` | NUMERIC(12, 6) | да |  |
| `volumetric_min_kg` | NUMERIC(12, 6) | да |  |
| `source` | VARCHAR(255) | нет |  |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет |  |

### `logistics_audit.weight_tolerance`

| Колонка | Тип | NULL | Ключ |
|---|---|---|---|
| `id` | INTEGER | нет | PK |
| `carrier` | VARCHAR(32) | нет | U1 |
| `percent` | NUMERIC(7, 4) | нет |  |
| `kg` | NUMERIC(12, 6) | нет |  |
| `updated_at` | TIMESTAMP WITH TIME ZONE | нет |  |
