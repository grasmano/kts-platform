// Runs the "Check" part of the screen (app/modules/logistics_audit/web/static/js/check.js) in the fake DOM with canned
// API answers and prints, as JSON, what it sent and what it showed. tests/unit/test_web_check.py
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

const MARKUP_NAME = "<i>bad</i>.xlsx";
const ORDER_FILE = "All orders 19.08.2026.xlsx";

function invoice(id, name, invoices, replaces) {
  return {
    id, status: replaces ? "pending_review" : "imported", duplicate: false, shipments: 3, rows: 15,
    unknown_charges: 0, products: 0, skipped_rows: 0, kind: "dpd_invoice", name, invoices,
    replaces: replaces || null, carrier: "dpd", service_from: "2026-08-20", service_to: "2026-08-21",
  };
}

function orders(id, name, day, source, count) {
  return {
    id, status: "imported", duplicate: false, shipments: 0, rows: count, unknown_charges: 0,
    products: 3, skipped_rows: 0, kind: "company_orders", carrier: "dpd", name, day, day_source: source,
    orders: count,
  };
}

function error(status, code, message) {
  return { status, body: { error: { code, message, hint: "HINT." } } };
}

const INVOICE_A = invoice(1, "a.xlsx", ["BC00000001"]);
const ORDERS_19 = orders(2, ORDER_FILE, "2026-08-19", "name", 3);
const ORDERS_SAVED = orders(3, "orders.xlsx", "2026-08-07", "workbook", 1);
const SAVED = { analysis_id: 9, invoices: ["BC00000001"] };

// What the check keeps over a change of language (R125): the files taken, with their answers.
const KEPT_FILES = JSON.stringify([
  { name: "a.xlsx", answer: INVOICE_A },
  { name: ORDER_FILE, answer: ORDERS_19 },
]);

const SCENARIOS = {
  fresh: { routes: {}, actions: [] },
  // Files taken and one refused; the language is switched: the taken ones are kept.
  keep_files: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A, ORDERS_19, error(422, "E2041", "NOT OURS.")] },
    actions: [
      ["files", "#file-input", ["a.xlsx", ORDER_FILE, "odd.xlsx"]],
      ["keep"],
    ],
  },
  // The page again after the switch: the kept files are back and can be checked.
  restored_files: {
    session: { "kts.keep.check": KEPT_FILES },
    routes: { "POST /api/logistics-audit/analyses": SAVED },
    actions: [["click", "#check-button"]],
  },
  // Something unreadable kept: the check starts empty, as always.
  restored_broken: { session: { "kts.keep.check": "{not json" }, routes: {}, actions: [] },
  // An invoice and two order files picked at once, then checked.
  add_and_check: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A, ORDERS_19, ORDERS_SAVED],
      "POST /api/logistics-audit/analyses": SAVED,
    },
    actions: [
      ["files", "#file-input", ["a.xlsx", ORDER_FILE, "orders.xlsx"]],
      ["click", "#check-button"],
    ],
  },
  // The same, dropped on the zone instead of picked in the dialog.
  drop: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A, ORDERS_19] },
    actions: [["drop", "#drop-zone", ["a.xlsx", ORDER_FILE]]],
  },
  choose: { routes: {}, actions: [["click", "#choose-files"]] },
  orders_only: {
    routes: { "POST /api/logistics-audit/imports": [ORDERS_19] },
    actions: [["files", "#file-input", [ORDER_FILE]]],
  },
  invoice_only: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A], "POST /api/logistics-audit/analyses": SAVED },
    actions: [
      ["files", "#file-input", ["a.xlsx"]],
      ["click", "#check-button"],
    ],
  },
  // Order files that start after the invoice's period: the screen warns before the check.
  late_orders: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A, orders(6, "late.xlsx", "2026-08-21", "name", 2)] },
    actions: [["files", "#file-input", ["a.xlsx", "late.xlsx"]]],
  },
  // A month of order files: the list folds into one line, opened on request.
  many_orders: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A, ...[1, 2, 3, 4, 5].map((n) => orders(10 + n, "orders-0" + n + ".xlsx", "2026-08-0" + n, "name", n))],
    },
    actions: [
      ["files", "#file-input", ["a.xlsx", "orders-01.xlsx", "orders-02.xlsx", "orders-03.xlsx", "orders-04.xlsx", "orders-05.xlsx"]],
      ["click", ".orders-toggle"],
      ["click", ".orders-toggle"],
    ],
  },
  // A file added by mistake is removed before the check.
  remove: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A, ORDERS_19], "POST /api/logistics-audit/analyses": SAVED },
    actions: [
      ["files", "#file-input", ["a.xlsx", ORDER_FILE]],
      ["click", '[data-remove="2"]'],
      ["click", "#check-button"],
    ],
  },
  // A file of neither kind is refused with its reason, and can be dismissed.
  rejected: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A, error(422, "E2041", "NOT-KIND.")],
    },
    actions: [
      ["files", "#file-input", ["a.xlsx", MARKUP_NAME]],
      ["click", ".rejected-dismiss"],
    ],
  },
  // The same file picked twice is one file on the list.
  twice: {
    routes: { "POST /api/logistics-audit/imports": [INVOICE_A, Object.assign({}, INVOICE_A, { duplicate: true })] },
    actions: [["files", "#file-input", ["a.xlsx", "a copy.xlsx"]]],
  },
  new_version: {
    routes: {
      "POST /api/logistics-audit/imports": [
        invoice(4, MARKUP_NAME, ["BC00000001"], { id: 1, name: "a.xlsx", imported_at: "2026-09-19T10:00:00+00:00" }),
      ],
    },
    actions: [["files", "#file-input", [MARKUP_NAME]]],
  },
  // A slow upload: while it runs nothing else can be started.
  busy: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A, { status: 200, body: ORDERS_19, delay: 60 }],
    },
    actions: [
      ["files", "#file-input", ["a.xlsx"]],
      ["files", "#file-input", [ORDER_FILE]],
    ],
  },
  check_refused: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A],
      "POST /api/logistics-audit/analyses": error(422, "E2043", "TWICE."),
    },
    actions: [
      ["files", "#file-input", ["a.xlsx"]],
      ["click", "#check-button"],
    ],
  },
  check_twice: {
    routes: {
      "POST /api/logistics-audit/imports": [INVOICE_A],
      "POST /api/logistics-audit/analyses": { status: 200, body: SAVED, delay: 5 },
    },
    actions: [
      ["files", "#file-input", ["a.xlsx"]],
      ["clicks", "#check-button", 2],
    ],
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

class FakeFormData {
  constructor() {
    this.entries = [];
  }

  append(name, value) {
    this.entries.push([name, value]);
  }
}

async function main() {
  const scenario = SCENARIOS[scenarioName];
  const document = new FakeDocument(language);
  document.body.setAttribute("data-ui-text", JSON.stringify(uiText));
  document.provide("div", "drop-zone");
  document.provide("button", "choose-files");
  document.provide("input", "file-input").files = [];
  document.provide("div", "loading-files");
  document.provide("div", "invoice-files");
  document.provide("div", "order-files");
  document.provide("div", "order-days");
  document.provide("div", "rejected-files");
  document.provide("button", "check-button").textContent = uiText["ui.check.button"];
  document.provide("p", "check-hint");
  document.provide("div", "check-message");

  const sent = [];
  const used = {};
  const fetch = (url, options) => {
    const method = (options && options.method) || "GET";
    const key = method + " " + url;
    const request = { method, url };
    if (options && options.body instanceof FakeFormData) {
      request.form = options.body.entries.map(([name, value]) => [name, value && value.name ? value.name : value]);
    } else if (options && options.body !== undefined) {
      request.json = JSON.parse(options.body);
      request.contentType = options.headers && options.headers["Content-Type"];
    }
    sent.push(request);
    let found = scenario.routes[key];
    if (Array.isArray(found)) {
      // Answers in turn; the last one repeats.
      const turn = used[key] || 0;
      used[key] = turn + 1;
      found = found[Math.min(turn, found.length - 1)];
    }
    const answer =
      found === undefined
        ? { status: 404, body: { error: { code: "E1002", message: "no route " + key, hint: "" } } }
        : typeof found.status === "number"
          ? found
          : { status: 200, body: found };
    const response = { ok: answer.status < 400, status: answer.status, json: () => Promise.resolve(answer.body) };
    return settle(answer.delay || 0).then(() => response);
  };
  const shownChecks = [];
  // The browser's storage for this tab, as the scenario left it (R125).
  const session = Object.assign({}, scenario.session || {});
  const window = {
    KtsScreen: { showCheck: (id) => shownChecks.push(id) },
    FormData: FakeFormData,
    sessionStorage: {
      getItem: (key) => (key in session ? session[key] : null),
      setItem: (key, value) => { session[key] = String(value); },
      removeItem: (key) => { delete session[key]; },
    },
  };

  new Function("document", "window", "fetch", "FormData", fs.readFileSync(scriptPath, "utf8"))(
    document,
    window,
    fetch,
    FakeFormData
  );
  await settle();

  const views = [];
  const snapshot = (label) => {
    views.push({
      label,
      loading: textOf(document.getElementById("loading-files")),
      invoices: textOf(document.getElementById("invoice-files")),
      orders: textOf(document.getElementById("order-files")),
      days: textOf(document.getElementById("order-days")),
      rejected: textOf(document.getElementById("rejected-files")),
      hint: textOf(document.getElementById("check-hint")),
      message: textOf(document.getElementById("check-message")),
      button: textOf(document.getElementById("check-button")),
      dialogs: document.getElementById("file-input").clicked || 0,
      // Every control and whether it is disabled.
      disabled: ["check-button", "choose-files"]
        .map((id) => [id, document.getElementById(id).hasAttribute("disabled")])
        .concat(
          document.body
            .querySelectorAll("[data-remove]")
            .map((button) => ["remove " + button.getAttribute("data-remove"), button.hasAttribute("disabled")])
        ),
    });
  };
  snapshot("start");
  for (const [kind, selector, value] of scenario.actions) {
    if (kind === "keep") {
      // What the header does before it reloads the page in another language.
      (window.KtsKeepers || []).forEach((keep) => keep());
      snapshot("keep");
      continue;
    }
    const target = document.body.querySelector(selector);
    if (!target) {
      throw new Error("nothing to " + kind + ": " + selector + "; sent " + JSON.stringify(sent));
    }
    const files = (Array.isArray(value) ? value : [value]).map((name) => ({ name }));
    if (kind === "clicks") {
      for (let count = 0; count < value; count += 1) target.dispatch("click");
    } else if (kind === "files") {
      // The person picked files in the dialog.
      target.files = files;
      target.dispatch("change");
    } else if (kind === "drop") {
      target.dispatch("dragover", { dataTransfer: {} });
      target.dispatch("drop", { dataTransfer: { files } });
    } else {
      target.dispatch(kind);
    }
    await settle();
    snapshot(kind + " " + selector);
  }
  await settle(100);
  snapshot("end");
  process.stdout.write(JSON.stringify({ sent, views, shownChecks, markup: MARKUP_NAME, session }));
}

main().catch((problem) => {
  process.stderr.write(String(problem && problem.stack ? problem.stack : problem));
  process.exit(1);
});
