// Runs the analysis screen (app/modules/logistics_audit/web/static/js/screen.js) in the fake DOM with canned API answers
// and prints, as JSON, what it asked for and what it showed. tests/unit/test_web_screen.py
// drives it. All data are fictional; the texts are the real catalogue's.
"use strict";

const fs = require("fs");
const path = require("path");
const { FakeDocument, textOf } = require("./fake_dom");

const [scriptPath, scenarioName, language] = process.argv.slice(2);
const catalogue = JSON.parse(
  fs.readFileSync(path.join(__dirname, "..", "..", "..", "..", "app", "modules", "logistics_audit", "i18n", language + ".json"), "utf8")
);
const uiText = {};
Object.keys(catalogue)
  .filter((key) => key.startsWith("ui."))
  .forEach((key) => {
    uiText[key] = catalogue[key];
  });

const MARKUP_CHARGE = '<b onclick="x()">Fee & more</b>';

const ANALYSES = {
  analyses: [
    { id: 7, performed_at: "2026-09-20T10:00:00+00:00", is_reference: false, versions: ["A"], shipments: 3, flagged: 2 },
    { id: 5, performed_at: "2026-09-10T10:00:00+00:00", is_reference: true, versions: ["A"], shipments: 3, flagged: 1 },
  ],
};

function summary(id) {
  return {
    id,
    performed_at: "2026-09-20T10:00:00+00:00",
    is_reference: false,
    versions: ["TEST-A"],
    invoices: [{ invoice_no: "BC00000001", total: "88.93" }],
    invoice_total: "88.93",
    shipments: 3,
    disputed_weight: { dpd_favour: "5.76", our_favour: "1.25", shipments: 2 },
    price: { overcharge: "2.24", undercharge: "1.00" },
    problems: { shipments: 2, overpaid: "8.00", underpaid: "2.25" },
    // The figures of the other tabs (R124).
    tabs: { limit: { charged: 4, questionable: 2 }, unchecked: 1, products: 2 },
    shipments_by_status: { OK: 3, OVERCHARGE: 1, MISSING_TARIFF: 1 },
    verdicts_by_status: { OK: 3, OVERCHARGE: 1, MISSING_TARIFF: 1 },
    groups: [
      { status: "MISSING_TARIFF", kind: "unchecked", rule: "surcharge", charge: "Road fee", verdicts: 1, shipments: 1 },
      { status: "OK", kind: "ok", rule: "base_price", charge: null, verdicts: 3, shipments: 3 },
      { status: "OVERCHARGE", kind: "problem", rule: "line_price", charge: MARKUP_CHARGE, verdicts: 1, shipments: 1 },
    ],
  };
}

function listed(page, total, ids) {
  return {
    total,
    page,
    page_size: 20,
    shipments: ids.map((id) => ({
      id,
      invoice_no: "BC00000001",
      consignment_no: "31000000000" + String(id).padStart(2, "0"),
      customer_ref: "REF-" + id,
      service_kind: "domestic",
      destination_country: null,
      sending_date: "2026-08-20",
      dpd_weight: "12",
      parcel_count: 1,
      total_price: "25.17",
      at_stake: id === 11 ? "5.76" : null,
      statuses: ["OK", "OVERCHARGE"],
    })),
  };
}

const CARD = {
  analysis_id: 7,
  shipment: {
    id: 11, invoice_no: "BC00000001", consignment_no: "3100000000011", primary_consignment_no: null,
    client_id: "400002", service_kind: "domestic", service_date: "2026-08-20", sending_date: "2026-08-20",
    origin_country: null, destination_country: null, dpd_weight: "12", parcel_count: 1,
    header_price: "17.76", total_price: "25.17", customer_ref: "REF-7", sku: "TS-SMALL", content: "Fictional lamp",
  },
  charge_lines: [
    { id: 1, charge_type: "Domestic services", parcel: null, scope: "shipment", is_header: true, is_known: true, amount: "17.76", currency: "PLN", problem: false },
    { id: 2, charge_type: MARKUP_CHARGE, parcel: "3100000000011", scope: "parcel", is_header: false, is_known: true, amount: "7.41", currency: "PLN", problem: true },
  ],
  verdicts: [
    { id: 21, rule: "weight", status: "WEIGHT_DISCREPANCY", reason: "discrepancy", problem: true, text: "WEIGHT-REASON-TEXT", charge_line_id: null, charge: null, unit: "kg", expected: "4", actual: "12", difference: "8", params: {}, tariff_version: null, order_row_id: 3, product_id: 4 },
    { id: 23, rule: "base_price", status: "OK", reason: "ok", problem: false, text: "BASE-REASON-TEXT", charge_line_id: null, charge: null, unit: "PLN", expected: "17.76", actual: "17.76", difference: "0.00", params: {}, tariff_version: "TEST-A", order_row_id: null, product_id: null },
    { id: 22, rule: "line_price", status: "OVERCHARGE", reason: "overcharge", problem: true, text: "LINE-REASON-TEXT", charge_line_id: 2, charge: MARKUP_CHARGE, unit: "PLN", expected: "7.00", actual: "7.41", difference: "0.41", params: {}, tariff_version: "TEST-A", order_row_id: null, product_id: null },
  ],
  // How our weight was reckoned (R114): the domestic floor keeps the volumetric weight out.
  weight_steps: [
    { key: "box_product", params: { length: "20", width: "25", height: "50" }, problem: false },
    { key: "volumetric", params: { length: "20", width: "25", height: "50", divisor: 6000, volumetric: "4.17" }, problem: false },
    { key: "gross", params: { gross: "4.00" }, problem: false },
    { key: "expected_below_floor", params: { expected: "4.00", floor: "10.00" }, problem: false },
    { key: "dpd_discrepancy", params: { actual: "12.00", difference: "+8.00", percent: "+200.0" }, problem: true },
    { key: "conclusion_weight_discrepancy", params: {}, problem: true },
  ],
  order: {
    id: 3, file: "All orders 19.08.2026.xlsx", file_date: "2026-08-19", carrier: "dpd", customer_ref: "REF-7",
    sku: "TS-SMALL", ean: "5900000000017", destination_country: "PL", postal_code: "00-950", service_kind: "domestic",
    parcel_weight: "4", length_cm: "20", width_cm: "25", height_cm: "50", dpd_guarantee: false,
  },
  product: {
    id: 4, file: "All orders 19.08.2026.xlsx", article_number: "TS-SMALL", ean: "5900000000017",
    gross_weight: "4", length_cm: "20", width_cm: "25", height_cm: "50", book_volumetric_weight: null,
    implausible_dimensions: false,
  },
};

// The same card for another shipment of the list.
function otherCard(id) {
  const card = JSON.parse(JSON.stringify(CARD));
  card.shipment.id = id;
  card.shipment.consignment_no = "31000000000" + String(id).padStart(2, "0");
  card.verdicts.forEach((verdict) => {
    verdict.text = "CARD-" + id + "-" + verdict.text;
  });
  return card;
}

// A summary told apart by its invoice number.
function summaryOf(id, invoiceNo) {
  return Object.assign(summary(id), { invoices: [{ invoice_no: invoiceNo, total: "88.93" }] });
}

// A summary with more unchecked groups, as the API marks them: a charge without a tariff and a
// check without data on the whole shipment. The problem and "in order" groups of summary() stay,
// and the "Not checked" tab must leave them out.
function uncheckedSummary(id) {
  const found = summary(id);
  found.groups = [
    { status: "MISSING_TARIFF", kind: "unchecked", rule: "line_price", charge: MARKUP_CHARGE, verdicts: 2, shipments: 2 },
    ...found.groups,
    { status: "MISSING_DATA", kind: "unchecked", rule: "weight", charge: null, verdicts: 1, shipments: 1 },
  ];
  return found;
}

// One product billed at different weights, another billed evenly (R113).
function productShipment(id, kind, dpd, expected, discrepancy, charged, conclusion) {
  return {
    shipment_id: id, consignment_no: "42000000000" + String(id).padStart(2, "0"), sending_date: "2026-08-20",
    service_kind: kind, destination_country: kind === "domestic" ? null : "FR", dpd_weight: dpd, expected,
    discrepancy, limit_charged: charged, limit_conclusion: conclusion,
  };
}

const PRODUCTS = {
  products: [
    {
      article: "SKU-A", shipments: 3, ours_min: "14.00", ours_max: "14.40", dpd_min: "15.00", dpd_avg: "27.29",
      dpd_max: "44.52", discrepancies: 2, limit_charged: 1, limit_doubtful: 1,
      shipments_list: [
        productShipment(21, "international", "44.52", "14.40", true, "18.20", "doubtful"),
        productShipment(26, "domestic", "22.34", "14.00", true, null, null),
        productShipment(23, "international", "15.00", "14.40", false, null, null),
      ],
    },
    {
      article: MARKUP_CHARGE, shipments: 1, ours_min: "48.00", ours_max: "48.00", dpd_min: "48.00", dpd_avg: "48.00",
      dpd_max: "48.00", discrepancies: 0, limit_charged: 1, limit_doubtful: 0,
      shipments_list: [productShipment(24, "international", "48.00", "48.00", false, "20.00", "founded")],
    },
  ],
  without_product: 1,
};

// A technical limit tab of many charges; DPD's weight falls row after row: 50.00, 49.00, ...
function manyLimitRows(count) {
  const conclusions = ["unfounded", "doubtful", "no_data", "founded"];
  const rows = [];
  for (let index = 0; index < count; index += 1) {
    rows.push({
      shipment_id: 100 + index, invoice_no: "BC00000001", consignment_no: "31000000001" + String(index).padStart(2, "0"),
      customer_ref: null, sending_date: "2026-08-20", destination_country: "FR", article: "SKU-A",
      dimensions: ["60", "40", "30"], gross: "14.00", volumetric: "14.40", divisor: 5000, expected: "14.40",
      dpd_weight: (50 - index).toFixed(2), limit: "31.50", charged: "18.20", conclusion: conclusions[index % 4],
    });
  }
  return {
    summary: { charged: count, charged_amount: "1.00", unfounded: 0, unfounded_amount: "0.00", doubtful: 0,
      doubtful_amount: "0.00", no_data: 0, unverifiable: 0, founded: count },
    rows,
  };
}

const LIST_BASE = "/api/logistics-audit/analyses/7/shipments?";
const PROBLEMS_FIRST = LIST_BASE + "view=problems&page=1&page_size=20";
const FILTERED = LIST_BASE + "status=OVERCHARGE&charge=" + encodeURIComponent(MARKUP_CHARGE);
const UNCHECKED_LIST =
  LIST_BASE + "status=MISSING_TARIFF&rule=line_price&charge=" + encodeURIComponent(MARKUP_CHARGE);

const SCENARIOS = {
  results: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": uncheckedSummary(7),
      "/api/logistics-audit/analyses/5": summary(5),
      [UNCHECKED_LIST + "&page=1&page_size=20"]: listed(1, 25, [11]),
      [UNCHECKED_LIST + "&page=2&page_size=20"]: listed(2, 25, [12]),
      [LIST_BASE + "status=MISSING_DATA&rule=weight&page=1&page_size=20"]: listed(1, 1, [13]),
      "/api/logistics-audit/analyses/7/shipments/11": CARD,
    },
    actions: [
      ["click", '[data-view="unchecked"]'],
      ["click", '[data-group-index="0"]'],
      ["click", '[data-page="2"]'],
      ["click", '[data-page="1"]'],
      ["click", '[data-group-index="2"]'],
      ["click", '[data-shipment-id="11"]'],
      ["change", "#analysis-select", "5"],
    ],
  },
  // Page 2 asked for, then page 1 before page 2 arrives: the later choice wins (R120).
  page_race: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": uncheckedSummary(7),
      [UNCHECKED_LIST + "&page=1&page_size=20"]: listed(1, 25, [11]),
      [UNCHECKED_LIST + "&page=2&page_size=20"]: { status: 200, body: listed(2, 25, [12]), delay: 40 },
    },
    actions: [
      ["click", '[data-view="unchecked"]'],
      ["click", '[data-group-index="0"]'],
      ["click-now", '[data-page="2"]'],
      ["click", '[data-page="1"]'],
    ],
  },
  // A column sorted on "All shipments": the server sorts the whole list, ascending, then
  // descending (R122).
  sorting: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
      [LIST_BASE + "sort=weight&order=asc&page=1&page_size=20"]: listed(1, 3, [13, 12, 11]),
      [LIST_BASE + "sort=weight&order=desc&page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
    },
    actions: [
      ["click", '[data-view="all"]'],
      ["click", '[data-sort="weight"]'],
      ["click", '[data-sort="weight"]'],
    ],
  },
  // Rows per page (R120): 50 chosen earlier in this browser; page 3; then "all", which the next
  // analysis keeps.
  page_size: {
    storage: { "kts.pageSize": "50" },
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/5": summary(5),
      [LIST_BASE + "view=problems&page=1&page_size=50"]: listed(1, 120, [11]),
      [LIST_BASE + "view=problems&page=3&page_size=50"]: listed(3, 120, [13]),
      [LIST_BASE + "view=problems&page=1&page_size=500"]: listed(1, 120, [11, 12, 13]),
      "/api/logistics-audit/analyses/5/shipments?view=problems&page=1&page_size=500": listed(1, 3, [11, 12, 13]),
    },
    actions: [
      ["click", '[data-page="3"]'],
      ["change", ".page-size", "0"],
      ["change", "#analysis-select", "5"],
    ],
  },
  // "All" rows over the server's page of 500 (R120, SECURITY_BASELINE §7): 501 shipments are
  // fetched as two pages, and the last one is shown.
  all_pages: {
    storage: { "kts.pageSize": "0" },
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "view=problems&page=1&page_size=500"]: listed(
        1,
        501,
        Array.from({ length: 500 }, (_, index) => 1000 + index)
      ),
      [LIST_BASE + "view=problems&page=2&page_size=500"]: listed(2, 501, [1500]),
    },
    actions: [],
  },
  // A table that comes whole is paged and sorted on the screen, without asking again (R120, R122).
  limit_pages: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/7/technical-limit": manyLimitRows(25),
    },
    actions: [
      ["click", '[data-view="limit"]'],
      ["click", '[data-page="2"]'],
      ["click", '[data-sort="dpd"]'],
      ["click", '[data-sort="dpd"]'],
    ],
  },
  // A group opened, closed and opened again before its first page arrives.
  reopened: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": uncheckedSummary(7),
      [UNCHECKED_LIST + "&page=1&page_size=20"]: { status: 200, body: listed(1, 1, [11]), delay: 5 },
    },
    actions: [
      ["click", '[data-view="unchecked"]'],["clicks", '[data-group-index="0"]', 3]],
  },
  // The first analysis fails late, after another one was chosen and shown.
  stale_error: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": { status: 404, body: { error: { code: "E1002", message: "STALE.", hint: "" } }, delay: 60 },
      "/api/logistics-audit/analyses/5": summary(5),
    },
    actions: [["change", "#analysis-select", "5"]],
  },
  // Another analysis is chosen and fails: nothing of the previous one may stay on the screen.
  switch_fails: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/5": { status: 404, body: { error: { code: "E1002", message: "GONE.", hint: "" } }, delay: 5 },
    },
    actions: [["change", "#analysis-select", "5"]],
  },
  // Another analysis is chosen and answers slowly: meanwhile the screen says it is loading.
  switch_slow: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/5": { status: 200, body: summary(5), delay: 40 },
    },
    actions: [["change", "#analysis-select", "5"]],
  },
  // Two shipments opened one after the other; the first card answers last.
  two_cards: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": uncheckedSummary(7),
      [UNCHECKED_LIST + "&page=1&page_size=20"]: listed(1, 2, [11, 12]),
      "/api/logistics-audit/analyses/7/shipments/11": { status: 200, body: otherCard(11), delay: 40 },
      "/api/logistics-audit/analyses/7/shipments/12": otherCard(12),
    },
    actions: [
      ["click", '[data-view="unchecked"]'],
      ["click", '[data-group-index="0"]'],
      ["click-now", '[data-shipment-id="11"]'],
      ["click", '[data-shipment-id="12"]'],
    ],
  },
  // The tabs of the result and the search (R110, R109).
  tabs: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/5": summary(5),
      [PROBLEMS_FIRST]: listed(1, 2, [11, 12]),
      [LIST_BASE + "page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
      [LIST_BASE + "view=problems&q=REF-12&page=1&page_size=20"]: listed(1, 1, [12]),
      [LIST_BASE + "q=REF-13&page=1&page_size=20"]: listed(1, 1, [13]),
    },
    actions: [
      ["type-search", "REF-12"],
      ["click", '[data-view="unchecked"]'],
      ["type-search", "REF-13"],
      ["click", '[data-view="all"]'],
      ["change", "#analysis-select", "5"],
    ],
  },
  // The technical limit tab: the summary, doubtful charges first, a row opens its card.
  limit_tab: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/7/technical-limit": {
        summary: { charged: 4, charged_amount: "74.20", unfounded: 1, unfounded_amount: "17.00", doubtful: 1, doubtful_amount: "18.20",
          no_data: 1, unverifiable: 0, founded: 1 },
        rows: [
          { shipment_id: 15, invoice_no: "BC00000001", consignment_no: "3100000000015", customer_ref: "REF-5", sending_date: "2026-08-20",
            destination_country: "FR", article: "SKU-B", dimensions: ["80", "60", "50"], gross: "28.00", volumetric: "48.00",
            divisor: 5000, expected: "48.00", dpd_weight: "31.50", limit: "31.50", charged: "17.00", conclusion: "unfounded" },
          { shipment_id: 11, invoice_no: "BC00000001", consignment_no: "3100000000011", customer_ref: "REF-1", sending_date: "2026-08-20",
            destination_country: "FR", article: MARKUP_CHARGE, dimensions: ["60", "40", "30"], gross: "14.00", volumetric: "14.40",
            divisor: 5000, expected: "14.40", dpd_weight: "44.52", limit: "31.50", charged: "18.20", conclusion: "doubtful" },
          { shipment_id: 13, invoice_no: "BC00000001", consignment_no: "3100000000013", customer_ref: null, sending_date: "2026-08-20",
            destination_country: "FR", article: null, dimensions: null, gross: null, volumetric: null,
            divisor: null, expected: null, dpd_weight: "40.00", limit: "31.50", charged: "19.00", conclusion: "no_data" },
        ],
      },
      "/api/logistics-audit/analyses/7/shipments/11": CARD,
    },
    actions: [
      ["click", '[data-view="limit"]'],
      ["click", '[data-shipment-id="11"]'],
    ],
  },
  // The tab asked for, then left before its answer: the late answer is dropped. No charge in
  // this analysis: its tab says 0 (R124).
  limit_left: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": Object.assign(summary(7), { tabs: { limit: { charged: 0, questionable: 0 }, unchecked: 0, products: 0 } }),
      "/api/logistics-audit/analyses/7/technical-limit": { status: 200, body: { summary: { charged: 0, charged_amount: "0.00", unfounded: 0,
        unfounded_amount: "0.00", doubtful: 0,
        doubtful_amount: "0.00", no_data: 0, unverifiable: 0, founded: 0 }, rows: [] }, delay: 40 },
    },
    actions: [
      ["click-now", '[data-view="limit"]'],
      ["click", '[data-view="all"]'],
    ],
  },
  // The "By product" tab (R113): products widest spread first; a row opens its shipments side by
  // side, heaviest first; a shipment opens its card.
  products_tab: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/7/products": PRODUCTS,
      "/api/logistics-audit/analyses/7/shipments/21": CARD,
    },
    actions: [
      ["click", '[data-view="products"]'],
      ["click", '[data-product-index="0"]'],
      ["click", '[data-shipment-id="21"]'],
      ["click", '[data-sort="dpd_max"]'],
      ["click", '[data-sort="dpd_max"]'],
    ],
  },
  // Filters of "All shipments" (R119): a status, then a charge on top, then a search in them;
  // another tab has no filters; another analysis starts without them.
  filters: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/5": summary(5),
      [PROBLEMS_FIRST]: listed(1, 1, [11]),
      "/api/logistics-audit/analyses/5/shipments?view=problems&page=1&page_size=20": listed(1, 1, [13]),
      [LIST_BASE + "page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
      [LIST_BASE + "status=OVERCHARGE&page=1&page_size=20"]: listed(1, 2, [11, 12]),
      [FILTERED + "&page=1&page_size=20"]: listed(1, 1, [11]),
      [FILTERED + "&q=REF-11&page=1&page_size=20"]: listed(1, 1, [11]),
      [LIST_BASE + "view=problems&q=REF-11&page=1&page_size=20"]: listed(1, 1, [11]),
      "/api/logistics-audit/analyses/5/shipments?page=1&page_size=20": listed(1, 1, [13]),
    },
    actions: [
      ["click", '[data-view="all"]'],
      ["change", "#filter-status", "OVERCHARGE"],
      ["change", "#filter-charge", MARKUP_CHARGE],
      ["type-search", "REF-11"],
      ["click", '[data-view="problems"]'],
      ["change", "#analysis-select", "5"],
      ["click", '[data-view="all"]'],
    ],
  },
  // No shipment linked to a product: the tab still says how many are not linked.
  products_empty: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/7/products": { products: [], without_product: 3 },
    },
    actions: [["click", '[data-view="products"]']],
  },
  // The tab asked for, then left before its answer: the late answer is dropped.
  products_left: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      "/api/logistics-audit/analyses/7/products": { status: 200, body: PRODUCTS, delay: 40 },
    },
    actions: [
      ["click-now", '[data-view="products"]'],
      ["click", '[data-view="all"]'],
    ],
  },
  // An analysis open in the history on "All shipments", filtered and searched; the language is
  // switched: all of it is kept (R125).
  keep_history: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
      [LIST_BASE + "status=OVERCHARGE&page=1&page_size=20"]: listed(1, 2, [11, 12]),
      [LIST_BASE + "status=OVERCHARGE&q=REF-11&page=1&page_size=20"]: listed(1, 1, [11]),
    },
    actions: [
      ["click", '[data-view="all"]'],
      ["change", "#filter-status", "OVERCHARGE"],
      ["type-search", "REF-11"],
      ["keep"],
    ],
  },
  // The page again after the switch: the same analysis, tab, filter and search.
  restore_history: {
    open: "none",
    session: { "kts.keep.screen": JSON.stringify({ tab: "history", checkRunId: null, check: null,
      history: { analysisId: "7", view: "all", q: "REF-11", status: "OVERCHARGE", charge: "" } }) },
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "status=OVERCHARGE&q=REF-11&page=1&page_size=20"]: listed(1, 1, [11]),
    },
    actions: [],
  },
  // A check's result on its "Overweight" tab, kept and shown again after the switch.
  restore_check: {
    open: "none",
    session: { "kts.keep.screen": JSON.stringify({ tab: "check", checkRunId: 9,
      check: { analysisId: "9", view: "limit", q: "", status: "", charge: "" }, history: null }) },
    routes: {
      "/api/logistics-audit/analyses/9": summary(9),
      "/api/logistics-audit/analyses/9/technical-limit": { summary: { charged: 0, charged_amount: "0.00", unfounded: 0,
        unfounded_amount: "0.00", doubtful: 0, doubtful_amount: "0.00", no_data: 0, unverifiable: 0, founded: 0 },
        rows: [] },
    },
    actions: [],
  },
  // An old link to the settings tab, "#settings" (D-63; the settings are a page of the platform
  // settings now, owner, UAT of Gate 5).
  hash_settings: {
    open: "none",
    hash: "#settings",
    routes: {},
    actions: [],
  },
  // The settings tab, open when the language was switched before the settings left the page:
  // nothing to open again, the page opens on the check.
  restore_settings: {
    open: "none",
    session: { "kts.keep.screen": JSON.stringify({ tab: "settings", checkRunId: null, check: null,
      history: { analysisId: "7", view: "all", q: "REF-11", status: "OVERCHARGE", charge: "" } }) },
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "status=OVERCHARGE&q=REF-11&page=1&page_size=20"]: listed(1, 1, [11]),
    },
    // The history, remembered over the switch too, opens as it was.
    actions: [["click", "#tab-history"]],
  },
  // An analysis of the history on "All shipments", filtered; the settings, then the check, then
  // the history again: the analysis is there as it was (R126).
  history_back: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [LIST_BASE + "page=1&page_size=20"]: listed(1, 3, [11, 12, 13]),
      [LIST_BASE + "status=OVERCHARGE&page=1&page_size=20"]: listed(1, 2, [11, 12]),
    },
    actions: [
      ["click", '[data-view="all"]'],
      ["change", "#filter-status", "OVERCHARGE"],
      ["click", "#tab-settings"],
      ["click", "#tab-check"],
      ["click", "#tab-history"],
    ],
  },
  // Remembered, then the choice taken back in the history: nothing to come back to (R126).
  history_unchosen: {
    routes: { "/api/logistics-audit/analyses": ANALYSES, "/api/logistics-audit/analyses/7": summary(7) },
    actions: [
      ["click", "#tab-settings"],
      ["click", "#tab-history"],
      ["change", "#analysis-select", ""],
      ["click", "#tab-settings"],
      ["click", "#tab-history"],
    ],
  },
  // A check's result on "Overweight"; the history and back: the same tab of the same check.
  check_back: {
    open: "none",
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/9": summary(9),
      "/api/logistics-audit/analyses/9/technical-limit": { summary: { charged: 0, charged_amount: "0.00", unfounded: 0,
        unfounded_amount: "0.00", doubtful: 0, doubtful_amount: "0.00", no_data: 0, unverifiable: 0, founded: 0 },
        rows: [] },
    },
    actions: [
      ["show-check", null, 9],
      ["click", '[data-view="limit"]'],
      ["click", "#tab-history"],
      ["click", "#tab-check"],
    ],
  },
  // Two searches in a row; the answer to the first arrives last and is dropped.
  search_race: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": summary(7),
      [PROBLEMS_FIRST]: listed(1, 2, [11, 12]),
      [LIST_BASE + "view=problems&q=REF-11&page=1&page_size=20"]: { status: 200, body: listed(1, 1, [11]), delay: 40 },
      [LIST_BASE + "view=problems&q=REF-12&page=1&page_size=20"]: listed(1, 1, [12]),
    },
    actions: [
      ["type-search-now", "REF-11"],
      ["type-search", "REF-12"],
    ],
  },
  // Two checks saved one after the other; the result of the first answers last.
  check_race: {
    open: "none",
    routes: {
      "/api/logistics-audit/analyses/8": { status: 200, body: summaryOf(8, "BC00000008"), delay: 40 },
      "/api/logistics-audit/analyses/12": summaryOf(12, "BC00000012"),
    },
    actions: [
      ["show-check-now", null, 8],
      ["show-check", null, 12],
    ],
  },
  // The page as it opens: nothing is asked for, nothing is shown (R108).
  fresh: { open: "none", routes: {}, actions: [] },
  // A check saved; the person looks into the history and comes back.
  check_result: {
    open: "none",
    routes: { "/api/logistics-audit/analyses/9": summary(9), "/api/logistics-audit/analyses": ANALYSES },
    actions: [
      ["show-check", null, 9],
      ["click", "#tab-history"],
      ["click", "#tab-check"],
    ],
  },
  // A check saved while the history is open is shown when the person returns to the check.
  check_in_history: {
    open: "history",
    routes: { "/api/logistics-audit/analyses/9": summary(9), "/api/logistics-audit/analyses": ANALYSES },
    actions: [
      ["show-check", null, 9],
      ["click", "#tab-check"],
    ],
  },
  history: { open: "history", routes: { "/api/logistics-audit/analyses": ANALYSES }, actions: [] },
  // A check saved, then the settings opened and the check again.
  settings: {
    open: "none",
    routes: { "/api/logistics-audit/analyses/9": summary(9) },
    actions: [
      ["show-check", null, 9],
      ["click", "#tab-settings"],
      ["click", "#tab-check"],
    ],
  },
  empty: { open: "history", routes: { "/api/logistics-audit/analyses": { analyses: [] } }, actions: [] },
  failing: {
    routes: {
      "/api/logistics-audit/analyses": ANALYSES,
      "/api/logistics-audit/analyses/7": { status: 404, body: { error: { code: "E1002", message: "MESSAGE.", hint: "HINT." } } },
    },
    actions: [],
  },
};

function tick() {
  return new Promise((resolve) => setImmediate(resolve));
}

async function settle(rounds) {
  const total = rounds === undefined ? 20 : rounds;
  for (let round = 0; round < total; round += 1) {
    await tick();
  }
}

async function main() {
  const scenario = SCENARIOS[scenarioName];
  const document = new FakeDocument(language);
  // The platform page gives the scripts their texts in data-ui-text on <body> (no inline script).
  document.body.setAttribute("data-ui-text", JSON.stringify(uiText));
  document.provide("div", "screen-alert");
  document.provide("select", "analysis-select");
  const empty = document.provide("p", "analysis-empty");
  empty.setAttribute("hidden", "hidden");
  document.provide("section", "summary");
  document.provide("a", "export-link");
  document.provide("input", "search-input");
  document.provide("button", "search-button");
  document.provide("div", "result-tabs");
  document.provide("div", "shipments");
  document.provide("div", "groups");
  document.provide("button", "tab-check");
  document.provide("button", "tab-history");
  document.provide("button", "tab-settings");
  document.provide("section", "check-view");
  document.provide("section", "history-view").setAttribute("hidden", "hidden");
  document.provide("section", "settings-view").setAttribute("hidden", "hidden");
  document.provide("section", "result").setAttribute("hidden", "hidden");
  document.provide("p", "result-placeholder");
  const modal = document.provide("div", "shipment-card");
  document.provide("h2", "shipment-card-title", modal);
  document.provide("div", "shipment-card-body", modal);

  const fetched = [];
  const used = {};
  let shown = 0;
  // A request other than GET is keyed by its method.
  const fetch = (url, options) => {
    const method = (options && options.method) || "GET";
    const key = method === "GET" ? url : method + " " + url;
    fetched.push(key);
    let found = scenario.routes[key];
    if (found === undefined && /\/shipments\?view=problems&page=1/.test(url)) {
      found = listed(1, 0, []);
    }
    if (Array.isArray(found)) {
      // Answers in turn; the last one repeats.
      const turn = used[url] || 0;
      used[url] = turn + 1;
      found = found[Math.min(turn, found.length - 1)];
    }
    const answer =
      found === undefined
        ? { status: 404, body: { error: { code: "E1002", message: "no route " + url, hint: "" } } }
        : typeof found.status === "number"
          ? found
          : { status: 200, body: found };
    const response = {
      ok: answer.status < 400,
      status: answer.status,
      json: () => Promise.resolve(answer.body),
    };
    // A delayed answer arrives after that many turns of the event loop.
    return settle(answer.delay || 0).then(() => response);
  };
  let settingsOpened = 0;
  const replaced = [];
  // The browser's storage: what a scenario kept before, and what the screen keeps (R120).
  const stored = Object.assign({}, scenario.storage || {});
  // The storage of this tab: what is kept over a change of language (R125).
  const session = Object.assign({}, scenario.session || {});
  const window = {
    sessionStorage: {
      getItem: (key) => (key in session ? session[key] : null),
      setItem: (key, value) => { session[key] = String(value); },
      removeItem: (key) => { delete session[key]; },
    },
    localStorage: {
      getItem: (key) => (key in stored ? stored[key] : null),
      setItem: (key, value) => { stored[key] = String(value); },
    },
    KtsSettings: { open: () => { settingsOpened += 1; } },
    location: { hash: scenario.hash || "", replace: (url) => { replaced.push(url); } },
    bootstrap: { Modal: { getOrCreateInstance: () => ({ show: () => { shown += 1; } }) } },
  };

  new Function("document", "window", "fetch", fs.readFileSync(scriptPath, "utf8"))(
    document,
    window,
    fetch
  );
  await settle();
  // Most scenarios look at a saved analysis: the history is opened and analysis 7 chosen.
  if (scenario.open !== "none") {
    document.getElementById("tab-history").dispatch("click");
    await settle();
    if (scenario.open !== "history") {
      const select = document.getElementById("analysis-select");
      select.value = scenario.open || "7";
      select.dispatch("change");
      await settle();
    }
  }
  const views = [];
  const snapshot = (label) => {
    views.push({
      label,
      summary: textOf(document.getElementById("summary")),
      groups: textOf(document.getElementById("groups")),
      shipments: textOf(document.getElementById("shipments")),
      tabs: textOf(document.getElementById("result-tabs")),
      search: document.getElementById("search-input").value,
      exportHref: document.getElementById("export-link").getAttribute("href"),
      card: textOf(document.getElementById("shipment-card-body")),
      // What the card marks red (R118).
      cardRed: document.getElementById("shipment-card-body").querySelectorAll(".text-danger").map(textOf),
      // The filters of "All shipments", where shown: chosen value and the choices (R119).
      filters: ["filter-status", "filter-charge"].map((id) => {
        const select = document.getElementById("shipments").querySelector("#" + id);
        return select ? { value: select.value, options: select.children.map(textOf) } : null;
      }),
      // What the lists mark red (R113).
      shipmentsRed: document.getElementById("shipments").querySelectorAll(".text-danger").map(textOf),
      // What the signs beside names say on hover (R118).
      cardHints: document.getElementById("shipment-card-body").querySelectorAll(".hint-icon").map((node) => node.getAttribute("title")),
      groupHints: document.getElementById("groups").querySelectorAll(".hint-icon").map((node) => node.getAttribute("title")),
      title: textOf(document.getElementById("shipment-card-title")),
      alert: textOf(document.getElementById("screen-alert")),
      emptyHidden: document.getElementById("analysis-empty").hasAttribute("hidden"),
      options: document.getElementById("analysis-select").children.map(textOf),
      selected: document.getElementById("analysis-select").value,
      resultHidden: document.getElementById("result").hasAttribute("hidden"),
      placeholderHidden: document.getElementById("result-placeholder").hasAttribute("hidden"),
      checkHidden: document.getElementById("check-view").hasAttribute("hidden"),
      historyHidden: document.getElementById("history-view").hasAttribute("hidden"),
      settingsHidden: document.getElementById("settings-view").hasAttribute("hidden"),
      settingsOpened,
      replaced: [...replaced],
      // The tables (R120, R121, R122): the shipments listed, in order; the pagers; the sorted
      // column and its direction; the products in order; how the tables are aligned.
      rowIds: ["shipments", "groups"].flatMap((id) =>
        document.getElementById(id).querySelectorAll(".shipment-row").map((node) => node.getAttribute("data-shipment-id"))),
      pagers: ["shipments", "groups"].flatMap((id) => document.getElementById(id).querySelectorAll(".list-footer").map(textOf)),
      sortedBy: ["shipments", "groups"].flatMap((id) => document.getElementById(id).querySelectorAll("th")
        .filter((node) => node.getAttribute("aria-sort") && node.getAttribute("aria-sort") !== "none")
        .map((node) => textOf(node) + " " + node.getAttribute("aria-sort"))),
      productRows: document.getElementById("shipments").querySelectorAll(".product-row").map((node) => textOf(node.children[0])),
      tables: ["shipments", "groups", "shipment-card-body"].flatMap((id) =>
        document.getElementById(id).querySelectorAll("table").map((node) => node.className)),
      rightAligned: ["shipments", "groups", "shipment-card-body"].reduce(
        (sum, id) => sum + document.getElementById(id).querySelectorAll(".text-end").length, 0),
      stored: Object.assign({}, stored),
      session: Object.assign({}, session),
      activeView: (document.getElementById("result-tabs").querySelector(".active") || { getAttribute: () => null })
        .getAttribute("data-view"),
    });
  };
  snapshot("start");
  for (const [kind, selector, value] of scenario.actions) {
    if (kind === "type-search" || kind === "type-search-now") {
      // The person types into the search field and presses Enter.
      const field = document.getElementById("search-input");
      field.value = selector;
      field.dispatch("keydown", { key: "Enter" });
      if (kind === "type-search-now") continue;
      await settle();
      snapshot(kind + " " + selector);
      continue;
    }
    if (kind === "keep") {
      // What the header does before it reloads the page in another language.
      (window.KtsKeepers || []).forEach((keep) => keep());
      snapshot("keep");
      continue;
    }
    if (kind === "show-check" || kind === "show-check-now") {
      // What the check does after it saved an analysis.
      window.KtsScreen.showCheck(value);
      if (kind === "show-check-now") continue;
      await settle();
      snapshot(kind + " " + value);
      continue;
    }
    const target = document.body.querySelector(selector);
    if (!target) {
      throw new Error(
        "nothing to " + kind + ": " + selector + "; asked for " + JSON.stringify(fetched) +
          "; alert: " + textOf(document.getElementById("screen-alert"))
      );
    }
    if (kind === "change") target.value = value;
    if (kind === "clicks") {
      // Several clicks in a row, none waiting for an answer.
      for (let count = 0; count < value; count += 1) target.dispatch("click");
    } else if (kind === "click-now") {
      // A click whose answer is not waited for: the next action follows at once.
      target.dispatch("click");
      continue;
    } else {
      target.dispatch(kind);
    }
    await settle();
    snapshot(kind + " " + selector);
  }
  // Late answers still arrive; what the screen shows then is what the person sees.
  await settle(100);
  snapshot("end");
  process.stdout.write(JSON.stringify({ fetched, views, modalShown: shown, markup: MARKUP_CHARGE }));
}

main().catch((error) => {
  process.stderr.write(String(error && error.stack ? error.stack : error));
  process.exit(1);
});
