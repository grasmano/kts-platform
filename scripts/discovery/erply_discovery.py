#!/usr/bin/env python3
"""Read-only, small-sample discovery against the official Erply Classic API.

This program intentionally contains a fixed allow-list of retrieval requests.  It
does not expose request or response payloads, so credentials, session keys, and
customer/product values are never written to the terminal or the discovery report.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


READ_ONLY_REQUESTS = frozenset(
    {
        "getAllowedWarehouses",
        "getBrands",
        "getProductStock",
        "getProducts",
        "getPurchaseDocuments",
        "getSalesDocuments",
        "getWarehouses",
    }
)
REQUIRED_ENV = ("ERPLY_CLIENT_CODE", "ERPLY_USERNAME", "ERPLY_PASSWORD")
SAMPLE_SIZE = 10
FINAL_PAGE_SIZE = 100
FINAL_MAX_PRODUCTS = 500
FINAL_MAX_OPEN_PURCHASE_ORDERS = 500


def load_dotenv(path: Path) -> None:
    """Load only the three required keys; never display the file or its values."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in REQUIRED_ENV or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ[key] = value


class ErplyReadOnlyClient:
    def __init__(self, client_code: str, username: str, password: str) -> None:
        if not client_code.isdigit() or len(client_code) > 6:
            raise RuntimeError("ERPLY_CLIENT_CODE must be the numeric Erply account number (up to 6 digits)")
        self.client_code = client_code
        self.username = username
        self.password = password
        self.session_key: str | None = None
        self._secrets = [client_code, username, password]
        # Erply's Classic API is hosted on the account-specific subdomain, not
        # on a shared api.erply.com hostname.
        self.api_url = f"https://{client_code}.erply.com/api/"

    def _safe_error(self, error: Exception | str) -> str:
        text = str(error)
        for secret in self._secrets:
            if secret:
                text = text.replace(secret, "[REDACTED]")
        return text[:300]

    def _post(self, parameters: dict[str, Any]) -> dict[str, Any]:
        """Send a form request without logging either request or response data."""
        encoded = urlencode(parameters).encode("utf-8")
        request = Request(self.api_url, data=encoded, method="POST")
        try:
            with urlopen(request, timeout=30) as response:  # nosec B310: fixed HTTPS URL
                body = response.read().decode("utf-8")
        except (HTTPError, URLError, TimeoutError) as error:
            raise RuntimeError(self._safe_error(error)) from error
        try:
            decoded = json.loads(body)
        except json.JSONDecodeError as error:
            raise RuntimeError("Erply returned a non-JSON response") from error
        if not isinstance(decoded, dict):
            raise RuntimeError("Erply returned an unexpected response structure")
        return decoded

    def authenticate(self) -> dict[str, Any]:
        response = self._post(
            {
                "request": "verifyUser",
                "clientCode": self.client_code,
                "username": self.username,
                "password": self.password,
                "responseType": "JSON",
                "sendContentType": 1,
            }
        )
        status = response.get("status", {})
        records = response.get("records", [])
        if status.get("responseStatus") != "ok" or not records:
            return response
        session_key = records[0].get("sessionKey")
        if not session_key:
            return response
        self.session_key = str(session_key)
        self._secrets.append(self.session_key)
        return response

    def read(self, request_name: str, **parameters: Any) -> dict[str, Any]:
        if request_name not in READ_ONLY_REQUESTS:
            raise ValueError(f"Blocked non-read-only request: {request_name}")
        if not self.session_key:
            raise RuntimeError("No authenticated Erply session")
        response = self._post(
            {
                "request": request_name,
                "clientCode": self.client_code,
                "sessionKey": self.session_key,
                "responseType": "JSON",
                "sendContentType": 1,
                **parameters,
            }
        )
        return response


def status_summary(response: dict[str, Any]) -> dict[str, Any]:
    status = response.get("status") or {}
    return {
        "ok": status.get("responseStatus") == "ok",
        "error_code": status.get("errorCode"),
        # Do not surface server-provided error text. It can echo submitted
        # parameters, and an error code is sufficient for follow-up.
        "error_message": "Erply returned an API error (server message redacted)."
        if status.get("responseStatus") != "ok"
        else None,
        "records_total": status.get("recordsTotal"),
        "records_in_response": status.get("recordsInResponse"),
    }


def records(response: dict[str, Any]) -> list[dict[str, Any]]:
    value = response.get("records")
    return value if isinstance(value, list) else []


def field_names(items: Iterable[dict[str, Any]], nested: str | None = None) -> list[str]:
    names: set[str] = set()
    for item in items:
        value: Any = item.get(nested, []) if nested else item
        if isinstance(value, list):
            for child in value:
                if isinstance(child, dict):
                    names.update(child.keys())
        elif isinstance(value, dict):
            names.update(value.keys())
    return sorted(names)


def request_probe(
    client: ErplyReadOnlyClient,
    request_name: str,
    errors: list[dict[str, Any]],
    **parameters: Any,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    try:
        response = client.read(request_name, **parameters)
    except RuntimeError as error:
        summary = {"ok": False, "error_code": None, "error_message": str(error)}
    else:
        summary = status_summary(response)
    if not summary["ok"]:
        errors.append({"request": request_name, **summary})
        return None, summary
    return response, summary


def has_any(names: Iterable[str], alternatives: Iterable[str]) -> bool:
    lower = {name.lower() for name in names}
    return any(candidate.lower() in lower for candidate in alternatives)


def classify(found: bool, partial: bool = False, blocked: bool = False) -> str:
    """Do not confuse an unavailable API with an unavailable data field."""
    if blocked:
        return "NEEDS_BUSINESS_CONFIRMATION"
    return "AVAILABLE_IN_ERPLY" if found else ("PARTIALLY_AVAILABLE" if partial else "NOT_FOUND")


def build_report(findings: dict[str, Any]) -> str:
    product_fields = findings["products"].get("fields", [])
    stock_fields = findings["stock"].get("fields", [])
    sales_fields = findings["sales"].get("document_fields", [])
    sales_row_fields = findings["sales"].get("row_fields", [])
    purchase_fields = findings["purchases"].get("document_fields", [])
    purchase_row_fields = findings["purchases"].get("row_fields", [])
    errors = findings["permission_errors"]
    discovery_blocked = findings["authentication"] != "SUCCESS"

    def observed(found: bool, partial: bool = False) -> str:
        return classify(found, partial=partial, blocked=discovery_blocked)

    # This is evidence-based: a field is AVAILABLE only when observed in a
    # successful, deliberately small sample.  A missing sample is not proof of
    # absence, so field-family alternatives become PARTIALLY_AVAILABLE.
    inputs = [
        ("Warehouses (ID and name)", observed(bool(findings["warehouses"].get("items"))), "getWarehouses/getAllowedWarehouses"),
        ("Product ID", observed(has_any(product_fields, ["productID", "id"])), "product sample"),
        ("SKU / product code", observed(has_any(product_fields, ["code"]), has_any(product_fields, ["code2", "code3"])), "product sample"),
        ("EAN / UPC", observed(has_any(product_fields, ["code2", "ean", "upc"]), has_any(product_fields, ["code"])), "product sample"),
        ("Product name", observed(has_any(product_fields, ["name"])), "product sample"),
        ("Brand", observed(has_any(product_fields, ["brandName", "brandID"])), "product sample"),
        ("Supplier", observed(has_any(product_fields, ["supplierName", "supplierID"])), "product sample"),
        ("Weight", observed(has_any(product_fields, ["weight", "netWeight", "grossWeight"])), "product sample"),
        ("Dimensions", observed(has_any(product_fields, ["length", "width", "height", "dimension"])), "product sample"),
        ("Package information", observed(has_any(product_fields, ["productPackages", "packages", "package"])), "product sample with getPackageInfo=1"),
        ("Purchase price / suggested cost", observed(has_any(product_fields + stock_fields, ["purchasePrice", "suggestedPurchasePrice", "averagePurchasePrice"])), "product/stock sample"),
        ("FIFO / inventory-cost fields", observed(has_any(product_fields + stock_fields, ["fifoCost", "averageCost", "unitCost"])), "product/stock sample"),
        ("Physical stock", observed(has_any(stock_fields, ["amountInStock"])), "getProductStock"),
        ("Reserved stock", observed(has_any(stock_fields, ["amountReserved"])), "getProductStock(getAmountReserved=1)"),
        ("Available stock", observed(has_any(stock_fields, ["amountInStock"]) and has_any(stock_fields, ["amountReserved"])), "derived: amountInStock − amountReserved"),
        ("Zero-stock SKU inclusion", "NEEDS_BUSINESS_CONFIRMATION", "Erply documents that normal stock sync omits zero stock; validate desired source/semantics"),
        ("Sales document dates and types", observed(has_any(sales_fields, ["date", "type"])), "earliest/latest small sample"),
        ("Sales warehouse", observed(has_any(sales_fields, ["warehouseID", "warehouseName"])), "sales sample"),
        ("Sales customer", observed(has_any(sales_fields, ["customerID", "customerName", "clientID", "clientName"])), "sales sample; Erply uses clientID/clientName"),
        ("Sales SKU/product rows and quantities", observed(has_any(sales_row_fields, ["productID", "code"]) and has_any(sales_row_fields, ["amount", "quantity"])), "sales rows sample"),
        ("Returns / credits", observed(has_any(sales_fields, ["type", "creditInvoiceType"]), partial=True), "CREDITINVOICE/type fields sample"),
        ("Purchase supplier", observed(has_any(purchase_fields, ["supplierID", "supplierName"])), "purchase-order sample"),
        ("Purchase SKU and ordered quantity", observed(has_any(purchase_row_fields, ["productID", "code"]) and has_any(purchase_row_fields, ["amount", "quantity"])), "purchase rows sample"),
        ("Purchase received quantity", observed(has_any(purchase_row_fields, ["amountReceived", "receivedAmount", "receivedQuantity"]), partial=has_any(purchase_fields, ["status"])), "purchase-order rows / status sample"),
        ("Purchase status/date/warehouse", observed(has_any(purchase_fields, ["status", "date", "warehouseID"])), "purchase-order sample"),
        ("ETA / expected delivery", observed(has_any(purchase_row_fields, ["deliveryDate"])), "purchase rows sample"),
        ("Purchase outstanding / open quantity", "NEEDS_BUSINESS_CONFIRMATION", "requires a business-validated reconciliation rule between PRCORDER and receipts/invoices"),
    ]

    def lines(values: Iterable[str]) -> str:
        values = list(values)
        return ", ".join(f"`{value}`" for value in values) if values else "_None observed in the limited sample._"

    warehouse_lines = findings["warehouses"].get("items", [])
    if warehouse_lines:
        warehouses = "\n".join(f"- `{item['id']}` — {item['name']}" for item in warehouse_lines)
    else:
        warehouses = "_No warehouse records were returned._"
    error_lines = "\n".join(
        f"- `{error['request']}`: code `{error.get('error_code')}`; {error.get('error_message') or 'no message returned'}"
        for error in errors
    ) or "_None observed._"
    counts = findings["request_counts"]

    table = "\n".join(f"| {name} | {state} | {evidence} |" for name, state, evidence in inputs)
    return f"""# Erply Discovery Report

Generated: {findings['generated_at']} UTC  
Mode: read-only, small samples only. No credentials, session keys, raw records, customer values, product values, or document values are included.

## Scope and confidence

This report reflects the account and permissions used for this run. `AVAILABLE_IN_ERPLY` means a relevant field was observed in a successful small response; it does not assert population completeness. `NOT_FOUND` means it was not observed in this run, not that it cannot exist elsewhere in Erply. Re-run after permissions/configuration changes.

Requests made: {", ".join(f"`{name}` × {count}" for name, count in sorted(counts.items())) or "_none_"}. Each document/product response was capped at {SAMPLE_SIZE} records; warehouse stock was sampled for at most {findings['warehouse_limit']} warehouses.

## Authentication and permission checks

Authentication: **{findings['authentication']}**  
Successful read probes: **{findings['successful_probes']}** / **{findings['total_probes']}**

### API permission or request errors

{error_lines}

## Warehouses

{warehouses}

## Required KTS Supply Planner inputs

| Input | Classification | Evidence / interpretation |
| --- | --- | --- |
{table}

## Observed field names (no values)

### Product catalogue

Records reported by API: `{findings['products'].get('records_total')}`; sample returned: `{findings['products'].get('records_in_response')}`.  
Fields: {lines(product_fields)}

Thermex discovery used the documented `searchName=Thermex` filter. API-reported matches: `{findings['products'].get('thermex_records_total')}`; sample returned: `{findings['products'].get('thermex_records_in_response')}`. Treat this as a **name/code/EAN search count**, not a confirmed brand count, until KTS confirms how Thermex is represented.

### Stock by warehouse

Observed stock fields: {lines(stock_fields)}

Per-warehouse probe summaries (no quantities):

{findings['stock'].get('warehouse_summaries_markdown', '_No successful stock probes._')}

### Sales history

Earliest matching document date observed: `{findings['sales'].get('earliest_date')}`. Latest matching document date observed: `{findings['sales'].get('latest_date')}`. This is a boundary probe, not a full history export.  
Observed document fields: {lines(sales_fields)}  
Observed row fields: {lines(sales_row_fields)}  
Observed document types in the two samples: {lines(findings['sales'].get('types', []))}

### Purchase orders/documents

Open-PO probe used `type=PRCORDER` and statuses `PENDING,PARTIALLY_RECEIVED,READY,RECEIVED`. Records reported by API: `{findings['purchases'].get('records_total')}`; sample returned: `{findings['purchases'].get('records_in_response')}`.  
Observed document fields: {lines(purchase_fields)}  
Observed row fields: {lines(purchase_row_fields)}

## Data-quality observations

- Field presence is sampled only; measure null/blank rates before using a field operationally.
- Erply documents that `getProductStock` normally omits zero-stock products. A planner must explicitly define which zero-stock SKUs are in scope.
- `amountInStock` includes reserved stock; available stock is derived as `amountInStock - amountReserved` when both are returned.
- Purchase-order status alone is not accepted as a reliable open-quantity calculation. Receipt/invoice linkage, partial receipts, cancellations and manual status changes need validation.
- Sales/purchase dates and document types need business interpretation (for example, which confirmations and credits affect demand).

## Questions for KTS / Anatoliy

1. Is Thermex always stored as the Erply brand, or can it appear only in names, supplier codes, groups, or custom fields?
2. Which product statuses, warehouses, and zero-stock SKUs belong in supply planning?
3. Which stock definition should drive planning: physical, available after reservations, or another operational rule?
4. Which sales documents represent demand, and how should returns, credit invoices, cancellations, and unfulfilled orders be treated?
5. What is the source of truth for received quantity and open quantity on a PO: Erply PO rows, linked purchase documents, warehouse receipts, or a manual process?
6. What does ETA mean operationally, and is Erply's row `deliveryDate` populated and maintained for purchase orders?
7. Are customer identifiers needed at all for planning, or should discovery/production reporting avoid them entirely?

## Official API references

- [Authentication / cURL example](https://learn-api.erply.com/getting-started/curl)
- [getProducts](https://learn-api.erply.com/requests/getproducts)
- [getProductStock](https://learn-api.erply.com/requests/getproductstock)
- [getSalesDocuments](https://learn-api.erply.com/requests/getsalesdocuments)
- [getPurchaseDocuments](https://learn-api.erply.com/requests/getpurchasedocuments)
"""


def is_populated(value: Any) -> bool:
    """Treat zero as a deliberately populated numeric value."""
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def percentage(numerator: int, denominator: int) -> str:
    return "n/a" if denominator == 0 else f"{(100 * numerator / denominator):.1f}%"


def completeness(products: list[dict[str, Any]]) -> list[tuple[str, int, int, str]]:
    total = len(products)
    checks: list[tuple[str, Any]] = [
        (
            "Supplier / manufacturer",
            lambda product: any(
                is_populated(product.get(field)) for field in ("supplierID", "supplierName", "manufacturerName")
            ),
        ),
        ("Gross weight", lambda product: is_populated(product.get("grossWeight"))),
        (
            "Dimensions (length + width + height)",
            lambda product: all(is_populated(product.get(field)) for field in ("length", "width", "height")),
        ),
        ("Package information", lambda product: bool(product.get("productPackages"))),
        ("Purchase price", lambda product: is_populated(product.get("purchasePrice"))),
        ("FIFO cost", lambda product: is_populated(product.get("FIFOCost"))),
        ("reorderMultiple", lambda product: is_populated(product.get("reorderMultiple"))),
    ]
    return [(label, sum(1 for product in products if check(product)), total, percentage(sum(1 for product in products if check(product)), total)) for label, check in checks]


def final_estimation_section(findings: dict[str, Any]) -> str:
    errors = findings["errors"]
    errors_markdown = "\n".join(
        f"- `{item['request']}`: code `{item.get('error_code')}`; {item.get('error_message') or 'no message returned'}"
        for item in errors
    ) or "_None observed._"
    warehouses = "\n".join(
        f"- `{item['id']}` — {item['name']}" for item in findings.get("warehouses", [])
    ) or "_No warehouse records returned._"
    brand = findings.get("brand", {})
    if brand.get("id") is None:
        brand_markdown = "Exact brand `Thermex`: **NOT_FOUND** in `getBrands`; no brand-filtered completeness calculation was made."
    else:
        brand_markdown = (
            f"Exact brand `Thermex`: **AVAILABLE_IN_ERPLY**; brand ID `{brand['id']}`; "
            f"API-reported product count `{brand.get('records_total')}`."
        )

    coverage = brand.get("coverage")
    if coverage:
        coverage_markdown = (
            f"Completeness scan processed `{coverage['processed']}` of `{coverage['api_total']}` Thermex products "
            f"(complete: **{'yes' if coverage['complete'] else 'no'}**)."
        )
        completeness_rows = "\n".join(
            f"| {label} | {filled} / {total} | {rate} |" for label, filled, total, rate in brand["completeness"]
        )
        completeness_markdown = f"{coverage_markdown}\n\n| Field | Populated | Completeness |\n| --- | ---: | ---: |\n{completeness_rows}"
    else:
        completeness_markdown = "_Not calculated because the exact Thermex brand was not available._"

    po = findings.get("purchase_orders", {})
    if po.get("coverage"):
        po_markdown = (
            f"Definition of open: `PRCORDER` with status `PENDING`, `PARTIALLY_RECEIVED`, or `READY` (not `RECEIVED`). "
            f"Processed `{po['coverage']['processed']}` of `{po['coverage']['api_total']}` matching PO documents "
            f"(complete: **{'yes' if po['coverage']['complete'] else 'no'}**).\n\n"
            f"Thermex-matched PO documents: `{po['documents_with_thermex']}`; Thermex PO rows: `{po['thermex_rows']}`; "
            f"rows with `deliveryDate`: `{po['rows_with_delivery_date']}`; completeness: **{percentage(po['rows_with_delivery_date'], po['thermex_rows'])}**."
        )
    else:
        po_markdown = "_Not calculated because the exact Thermex brand/product set was not available._"

    return f"""
## Final estimation checks

Generated: {findings['generated_at']} UTC. This final pass used only `verifyUser`, `getAllowedWarehouses`, `getWarehouses`, `getBrands`, `getProducts`, and `getPurchaseDocuments`. No customer or commercial record values, supplier prices, credentials, or session keys are included.

### Authentication and errors

Authentication: **{findings['authentication']}**

{errors_markdown}

### Thermex brand and catalogue completeness

{brand_markdown}

{completeness_markdown}

Population definitions: supplier/manufacturer is populated when at least one of `supplierID`, `supplierName`, or `manufacturerName` is present; dimensions require all of `length`, `width`, and `height`; package information requires non-empty `productPackages`. Numeric zero is counted as populated, not missing.

### Relevant/open Thermex purchase orders

{po_markdown}

Received/open quantity is intentionally **not** calculated. It remains a KTS business/integration question requiring a validated reconciliation between PO rows and receiving/purchase documents.

### Warehouses requiring business mapping

{warehouses}

**NEEDS_BUSINESS_CONFIRMATION:** KTS must map `Põhiladu`, `POLAND`, `GRL Poland`, and `GLA Pooland` to planning roles, and confirm the intended treatment and future creation/mapping of the Spain warehouse.

Official API references: [getBrands](https://learn-api.erply.com/requests/getbrands), [getProducts](https://learn-api.erply.com/requests/getproducts), [getPurchaseDocuments](https://learn-api.erply.com/requests/getpurchasedocuments).
"""


def run_final_estimation(args: argparse.Namespace) -> dict[str, Any]:
    load_dotenv(args.env_file)
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"Missing required .env variable(s): {', '.join(missing)}")
    client = ErplyReadOnlyClient(*(os.environ[name] for name in REQUIRED_ENV))
    findings: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "authentication": "FAILED",
        "errors": [],
        "warehouses": [],
        "brand": {},
        "purchase_orders": {},
    }
    try:
        auth = client.authenticate()
    except RuntimeError as error:
        findings["errors"].append({"request": "verifyUser", "error_code": None, "error_message": str(error)})
        return findings
    auth_summary = status_summary(auth)
    if not auth_summary["ok"] or not client.session_key:
        findings["errors"].append({"request": "verifyUser", **auth_summary})
        return findings
    findings["authentication"] = "SUCCESS"

    def probe(name: str, **params: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        return request_probe(client, name, findings["errors"], **params)

    allowed, _ = probe("getAllowedWarehouses")
    warehouse_response, _ = probe("getWarehouses", recordsOnPage=100, pageNo=1)
    warehouse_records = records(warehouse_response or {}) or records(allowed or {})
    findings["warehouses"] = [
        {"id": item.get("warehouseID", item.get("id", "unknown")), "name": item.get("name", "(unnamed)")}
        for item in warehouse_records
    ]

    brands_response, _ = probe("getBrands")
    exact_brands = [
        item for item in records(brands_response or {}) if str(item.get("name", "")).casefold() == "thermex"
    ]
    if len(exact_brands) != 1:
        if len(exact_brands) > 1:
            findings["errors"].append(
                {"request": "getBrands", "error_code": None, "error_message": "Multiple exact Thermex brands returned; needs business confirmation."}
            )
        return findings
    brand_id = exact_brands[0].get("brandID")
    findings["brand"]["id"] = brand_id

    first_products, first_summary = probe(
        "getProducts", brandID=brand_id, recordsOnPage=FINAL_PAGE_SIZE, pageNo=1, getFIFOCost=1, getPackageInfo=1
    )
    api_total = int(first_summary.get("records_total") or len(records(first_products or {})))
    product_pages = min((api_total + FINAL_PAGE_SIZE - 1) // FINAL_PAGE_SIZE, FINAL_MAX_PRODUCTS // FINAL_PAGE_SIZE)
    thermex_products = records(first_products or {})
    for page in range(2, product_pages + 1):
        response, _ = probe(
            "getProducts", brandID=brand_id, recordsOnPage=FINAL_PAGE_SIZE, pageNo=page, getFIFOCost=1, getPackageInfo=1
        )
        thermex_products.extend(records(response or {}))
    product_complete = api_total <= FINAL_MAX_PRODUCTS and len(thermex_products) >= api_total
    findings["brand"].update(
        records_total=api_total,
        coverage={"processed": len(thermex_products), "api_total": api_total, "complete": product_complete},
        completeness=completeness(thermex_products),
    )
    if not product_complete:
        return findings

    thermex_ids = {item.get("productID") for item in thermex_products if item.get("productID") is not None}
    first_pos, first_po_summary = probe(
        "getPurchaseDocuments",
        type="PRCORDER",
        status="PENDING,PARTIALLY_RECEIVED,READY",
        orderBy="dateAndNumber",
        orderByDir="desc",
        recordsOnPage=FINAL_PAGE_SIZE,
        pageNo=1,
        getRowsForAllInvoices=1,
    )
    po_total = int(first_po_summary.get("records_total") or len(records(first_pos or {})))
    po_pages = min((po_total + FINAL_PAGE_SIZE - 1) // FINAL_PAGE_SIZE, FINAL_MAX_OPEN_PURCHASE_ORDERS // FINAL_PAGE_SIZE)
    purchase_orders = records(first_pos or {})
    for page in range(2, po_pages + 1):
        response, _ = probe(
            "getPurchaseDocuments",
            type="PRCORDER",
            status="PENDING,PARTIALLY_RECEIVED,READY",
            orderBy="dateAndNumber",
            orderByDir="desc",
            recordsOnPage=FINAL_PAGE_SIZE,
            pageNo=page,
            getRowsForAllInvoices=1,
        )
        purchase_orders.extend(records(response or {}))
    matched_rows = [
        row for order in purchase_orders for row in (order.get("rows") or []) if row.get("productID") in thermex_ids
    ]
    findings["purchase_orders"] = {
        "coverage": {"processed": len(purchase_orders), "api_total": po_total, "complete": po_total <= FINAL_MAX_OPEN_PURCHASE_ORDERS and len(purchase_orders) >= po_total},
        "documents_with_thermex": sum(
            1 for order in purchase_orders if any(row.get("productID") in thermex_ids for row in (order.get("rows") or []))
        ),
        "thermex_rows": len(matched_rows),
        "rows_with_delivery_date": sum(1 for row in matched_rows if is_populated(row.get("deliveryDate"))),
    }
    return findings


def run(args: argparse.Namespace) -> dict[str, Any]:
    load_dotenv(args.env_file)
    missing = [name for name in REQUIRED_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError(f"Missing required .env variable(s): {', '.join(missing)}")

    client = ErplyReadOnlyClient(*(os.environ[name] for name in REQUIRED_ENV))
    findings: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "authentication": "FAILED",
        "permission_errors": [],
        "request_counts": Counter(),
        "warehouse_limit": args.warehouse_limit,
        "warehouses": {"items": []},
        "products": {},
        "stock": {"fields": [], "warehouse_summaries_markdown": ""},
        "sales": {},
        "purchases": {},
        "successful_probes": 0,
        "total_probes": 0,
    }
    findings["request_counts"]["verifyUser"] += 1
    try:
        auth = client.authenticate()
    except RuntimeError as error:
        findings["permission_errors"].append(
            {
                "request": "verifyUser",
                "ok": False,
                "error_code": None,
                "error_message": str(error),
            }
        )
        return findings
    auth_status = status_summary(auth)
    if not auth_status["ok"] or not client.session_key:
        findings["permission_errors"].append({"request": "verifyUser", **auth_status})
        return findings
    findings["authentication"] = "SUCCESS"

    def probe(name: str, **params: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        findings["request_counts"][name] += 1
        findings["total_probes"] += 1
        response, summary = request_probe(client, name, findings["permission_errors"], **params)
        if summary["ok"]:
            findings["successful_probes"] += 1
        return response, summary

    allowed, _ = probe("getAllowedWarehouses")
    warehouses_response, _ = probe("getWarehouses", recordsOnPage=100, pageNo=1)
    warehouse_records = records(warehouses_response or {}) or records(allowed or {})
    findings["warehouses"]["items"] = [
        {"id": item.get("warehouseID", item.get("id", "unknown")), "name": item.get("name", "(unnamed)")}
        for item in warehouse_records
    ]

    products, product_summary = probe(
        "getProducts", recordsOnPage=SAMPLE_SIZE, pageNo=1, getFIFOCost=1, getPackageInfo=1
    )
    product_records = records(products or {})
    findings["products"].update(
        fields=field_names(product_records),
        records_total=product_summary.get("records_total"),
        records_in_response=product_summary.get("records_in_response"),
    )
    thermex, thermex_summary = probe("getProducts", searchName="Thermex", recordsOnPage=SAMPLE_SIZE, pageNo=1)
    findings["products"].update(
        thermex_records_total=thermex_summary.get("records_total"),
        thermex_records_in_response=thermex_summary.get("records_in_response"),
    )

    # getProductStock is not paginated. Always constrain it to the product IDs
    # returned by the already-paginated product sample; never request a whole
    # warehouse inventory during discovery.
    sampled_product_ids = [str(item["productID"]) for item in product_records if item.get("productID") is not None]
    stock_fields: set[str] = set()
    stock_summaries: list[str] = []
    for warehouse in findings["warehouses"]["items"][: args.warehouse_limit]:
        if not sampled_product_ids:
            stock_summaries.append(
                f"- `{warehouse['id']}` — {warehouse['name']}: skipped because the product sample supplied no product IDs"
            )
            continue
        warehouse_id = warehouse["id"]
        response, summary = probe(
            "getProductStock",
            warehouseID=warehouse_id,
            productIDs=",".join(sampled_product_ids),
            getAmountReserved=1,
            getSuggestedPurchasePrice=1,
            getAveragePrices=1,
        )
        stock_fields.update(field_names(records(response or {})))
        stock_summaries.append(
            f"- `{warehouse_id}` — {warehouse['name']}: API total `{summary.get('records_total')}`, sample `{summary.get('records_in_response')}`"
        )
    findings["stock"].update(fields=sorted(stock_fields), warehouse_summaries_markdown="\n".join(stock_summaries))

    sales_responses: list[dict[str, Any]] = []
    for direction, label in (("asc", "earliest"), ("desc", "latest")):
        response, _ = probe(
            "getSalesDocuments",
            dateFrom="1900-01-01",
            dateTo="2100-01-01",
            orderBy="dateAndNumber",
            orderByDir=direction,
            recordsOnPage=5,
            pageNo=1,
            getRowsForAllInvoices=1,
        )
        if response:
            sales_responses.extend(records(response))
            dates = [str(item.get("date")) for item in records(response) if item.get("date")]
            if dates:
                findings["sales"][f"{label}_date"] = min(dates) if label == "earliest" else max(dates)
    findings["sales"].update(
        document_fields=field_names(sales_responses),
        row_fields=field_names(sales_responses, "rows"),
        types=sorted({str(item["type"]) for item in sales_responses if item.get("type")}),
    )

    purchases, purchase_summary = probe(
        "getPurchaseDocuments",
        type="PRCORDER",
        status="PENDING,PARTIALLY_RECEIVED,READY,RECEIVED",
        orderBy="dateAndNumber",
        orderByDir="desc",
        recordsOnPage=SAMPLE_SIZE,
        pageNo=1,
        getRowsForAllInvoices=1,
        getCost=1,
    )
    purchase_records = records(purchases or {})
    findings["purchases"].update(
        document_fields=field_names(purchase_records),
        row_fields=field_names(purchase_records, "rows"),
        records_total=purchase_summary.get("records_total"),
        records_in_response=purchase_summary.get("records_in_response"),
    )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Erply discovery for KTS Baltic")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), help="credentials file (default: .env)")
    parser.add_argument(
        "--output", type=Path, default=Path("docs/discovery/ERPLY_DISCOVERY.md"), help="sanitized Markdown report"
    )
    parser.add_argument("--warehouse-limit", type=int, default=20, help="maximum warehouses to probe (default: 20)")
    parser.add_argument(
        "--final-estimation",
        action="store_true",
        help="run only the narrow Thermex/completeness and open-PO estimation checks",
    )
    args = parser.parse_args()
    if args.warehouse_limit < 1:
        parser.error("--warehouse-limit must be at least 1")
    try:
        if args.final_estimation:
            final_findings = run_final_estimation(args)
            existing = args.output.read_text(encoding="utf-8") if args.output.is_file() else "# Erply Discovery Report\n"
            base_report = existing.split("\n## Final estimation checks\n", 1)[0].rstrip()
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(base_report + "\n" + final_estimation_section(final_findings), encoding="utf-8")
            if final_findings["authentication"] != "SUCCESS":
                print("Authentication failed. A sanitized final-estimation section was written; no further requests were made.", file=sys.stderr)
                return 1
            print(f"Read-only final estimation checks complete. Sanitized report updated at {args.output}.")
            return 0
        findings = run(args)
    except RuntimeError as error:
        print(f"Discovery stopped: {error}", file=sys.stderr)
        return 2
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(build_report(findings), encoding="utf-8")
    if findings["authentication"] != "SUCCESS":
        print("Authentication failed. A sanitized report was written; no further requests were made.", file=sys.stderr)
        return 1
    print(f"Read-only discovery complete. Sanitized report written to {args.output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
