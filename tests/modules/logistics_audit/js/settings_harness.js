// Runs the settings screen (app/modules/logistics_audit/web/static/js/settings.js) in the fake DOM with canned API answers
// and prints, as JSON, what it sent and what it showed. tests/unit/test_web_settings.py drives it.
// All data are fictional; the texts are the real catalogue's.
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

const MARKUP = "<b>Fee & more</b>";
const CHARGES = ["Domestic services", "Fuel fee 0-20 kg", "Road fee", MARKUP];

function tolerances(overrides, global, weight) {
  return {
    global: global || { percent: "10", absolute: "0.50" },
    overrides,
    charges: CHARGES,
    weight: weight || { percent: "10", kg: "1" },
  };
}

const ROAD = { charge: "Road fee", percent: "5", absolute: "0.10" };
const WITH_ROAD = tolerances([ROAD]);

function error(status, code, message) {
  return { status, body: { error: { code, message, hint: "HINT." } } };
}


// The loaded files (R097): an invoice used by checks 3 and 5, an order file used by check 3, and
// an order file no check used, loaded long ago. The period is 30 days: only the last is older.
const INVOICE_FILE = {
  id: 1, kind: "dpd_invoice", name: "BC00000001.xlsx", imported_at: "2026-09-29T08:00:00+00:00", day: null,
  invoices: ["BC00000001"], shipments: 2, orders: 0, analyses: [3, 5], expired: false,
};
const ORDERS_FILE = {
  id: 2, kind: "company_orders", name: "All orders 19.08.2026.xlsx", imported_at: "2026-09-28T08:00:00+00:00",
  day: "2026-08-19", invoices: [], shipments: 0, orders: 3, analyses: [3], expired: false,
};
const OLD_FILE = {
  id: 4, kind: "company_orders", name: MARKUP + ".xlsx", imported_at: "2026-06-01T08:00:00+00:00",
  day: "2026-05-31", invoices: [], shipments: 0, orders: 7, analyses: [], expired: true,
};
const CHECKS = [
  { id: 3, performed_at: "2026-09-29T09:00:00+00:00" },
  { id: 5, performed_at: "2026-09-29T10:30:00+00:00" },
];
function loadedFiles(files, days) {
  return { retention_days: days === undefined ? 30 : days, files, analyses: CHECKS };
}
const FILES = loadedFiles([INVOICE_FILE, ORDERS_FILE, OLD_FILE]);

function base(extra) {
  return Object.assign(
    {
      "GET /api/logistics-audit/settings/tolerances": WITH_ROAD,
      "GET /api/logistics-audit/settings/files": FILES,
    },
    extra
  );
}

function deleted(files, analyses, shipments, orders, left) {
  return Object.assign({ deleted: { files, analyses, shipments, orders } }, left);
}

const SCENARIOS = {
  show: { routes: base({}), actions: [] },
  // The platform's settings page: the script opens the screen itself (owner, UAT of Gate 5).
  page_opens: { page: true, routes: base({}), actions: [] },
  empty: {
    routes: base({ "GET /api/logistics-audit/settings/tolerances": tolerances([]) }),
    actions: [],
  },
  save: {
    routes: base({ "PUT /api/logistics-audit/settings/tolerances": tolerances([ROAD], { percent: "12.5", absolute: "1.00" }) }),
    actions: [
      ["type", "#tol-percent", "12,5"],
      ["type", "#tol-absolute", "1"],
      ["click", "#tol-save"],
    ],
  },
  save_invalid: {
    routes: base({}),
    actions: [
      ["type", "#tol-percent", "150"],
      ["click", "#tol-save"],
      ["type", "#tol-percent", "10"],
      ["type", "#tol-absolute", "0.505"],
      ["click", "#tol-save"],
    ],
  },
  save_refused: {
    routes: base({ "PUT /api/logistics-audit/settings/tolerances": error(422, "E2030", "BAD.") }),
    actions: [["click", "#tol-save"]],
  },
  add_override: {
    routes: base({
      "PUT /api/logistics-audit/settings/tolerances": tolerances([{ charge: "Fuel fee 0-20 kg", percent: "3", absolute: "0.20" }, ROAD]),
    }),
    actions: [
      ["type", "#ovr-charge", "Fuel fee 0-20 kg"],
      ["type", "#ovr-percent", "3"],
      ["type", "#ovr-absolute", "0,2"],
      ["click", "#ovr-add"],
    ],
  },
  add_without_charge: {
    routes: base({}),
    actions: [
      ["type", "#ovr-percent", "3"],
      ["type", "#ovr-absolute", "1"],
      ["click", "#ovr-add"],
    ],
  },
  remove_override: {
    routes: base({ "DELETE /api/logistics-audit/settings/tolerances": tolerances([]) }),
    actions: [["click", '[data-remove-override="Road fee"]']],
  },
  markup: {
    routes: base({ "GET /api/logistics-audit/settings/tolerances": tolerances([{ charge: MARKUP, percent: "1", absolute: "1.00" }]) }),
    actions: [],
  },
  save_weight: {
    routes: base({ "PUT /api/logistics-audit/settings/weight": tolerances([ROAD], null, { percent: "15", kg: "2.5" }) }),
    actions: [
      ["type", "#wt-percent", "15"],
      ["type", "#wt-kg", "2,5"],
      ["click", "#wt-save"],
    ],
  },
  save_weight_invalid: {
    routes: base({}),
    actions: [
      ["type", "#wt-kg", "0,0005"],
      ["click", "#wt-save"],
    ],
  },
  // A slow save: meanwhile nothing else can be started.
  busy: {
    routes: base({ "PUT /api/logistics-audit/settings/tolerances": { status: 200, body: WITH_ROAD, delay: 60 } }),
    actions: [["click", "#tol-save"]],
  },
  // --- the loaded files (R097) ---
  // One file: the confirmation names it, what goes with it and the checks; then it is deleted.
  delete_one: {
    routes: base({ "DELETE /api/logistics-audit/settings/files": deleted(1, 2, 2, 0, loadedFiles([ORDERS_FILE, OLD_FILE])) }),
    actions: [
      ["click", '[data-delete-file="1"]'],
      ["click", "#confirm-delete"],
    ],
  },
  // Cancelled: nothing is sent, the confirmation goes away.
  delete_cancel: {
    routes: base({}),
    actions: [
      ["click", '[data-delete-file="2"]'],
      ["click", "#confirm-cancel"],
    ],
  },
  // The files older than the period, in one action.
  delete_expired: {
    routes: base({ "DELETE /api/logistics-audit/settings/files": deleted(1, 0, 0, 7, loadedFiles([INVOICE_FILE, ORDERS_FILE])) }),
    actions: [
      ["click", "#delete-expired"],
      ["click", "#confirm-delete"],
    ],
  },
  // Two files that share check 3: it is named once.
  delete_two: {
    routes: base({}),
    actions: [
      ["click", '[data-delete-file="1"]'],
      ["click", '[data-delete-file="2"]'],
    ],
  },
  // A refusal says why with its code; nothing is lost from the list.
  delete_refused: {
    routes: base({ "DELETE /api/logistics-audit/settings/files": error(409, "E1105", "A CHECK RUNS.") }),
    actions: [
      ["click", '[data-delete-file="1"]'],
      ["click", "#confirm-delete"],
    ],
  },
  // While the deletion runs, nothing else can be started.
  delete_busy: {
    routes: base({
      "DELETE /api/logistics-audit/settings/files": { status: 200, body: deleted(1, 2, 2, 0, loadedFiles([ORDERS_FILE, OLD_FILE])), delay: 60 },
    }),
    actions: [
      ["click", '[data-delete-file="1"]'],
      ["click-now", "#confirm-delete"],
      ["click", "#rt-save"],
    ],
  },
  // No period: nothing marked, no "delete older" action.
  files_no_period: {
    routes: base({ "GET /api/logistics-audit/settings/files": loadedFiles([INVOICE_FILE, ORDERS_FILE], null) }),
    actions: [],
  },
  files_none: {
    routes: base({ "GET /api/logistics-audit/settings/files": loadedFiles([], null) }),
    actions: [],
  },
  retention_save: {
    routes: base({ "PUT /api/logistics-audit/settings/retention": loadedFiles([INVOICE_FILE, ORDERS_FILE, OLD_FILE], 90) }),
    actions: [
      ["type", "#rt-days", " 90 "],
      ["click", "#rt-save"],
    ],
  },
  retention_clear: {
    routes: base({
      "PUT /api/logistics-audit/settings/retention": loadedFiles([INVOICE_FILE, ORDERS_FILE, Object.assign({}, OLD_FILE, { expired: false })], null),
    }),
    actions: [
      ["type", "#rt-days", "  "],
      ["click", "#rt-save"],
    ],
  },
  retention_invalid: {
    routes: base({}),
    actions: [
      ["type", "#rt-days", "1,5"],
      ["click", "#rt-save"],
    ],
  },
  // The tab opened twice; the first answer arrives last and is dropped.
  reopened: {
    open: "twice",
    routes: base({
      "GET /api/logistics-audit/settings/tolerances": [
        { status: 200, body: tolerances([], { percent: "77", absolute: "7.00" }), delay: 40 },
        WITH_ROAD,
      ],
    }),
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
  document.body.setAttribute("data-ui-text", JSON.stringify(uiText));
  document.provide("input", "tol-percent");
  document.provide("input", "tol-absolute");
  document.provide("button", "tol-save");
  document.provide("p", "tol-error");
  document.provide("div", "tol-message");
  document.provide("input", "wt-percent");
  document.provide("input", "wt-kg");
  document.provide("button", "wt-save");
  document.provide("p", "wt-error");
  document.provide("div", "overrides");
  document.provide("select", "ovr-charge");
  document.provide("input", "ovr-percent");
  document.provide("input", "ovr-absolute");
  document.provide("button", "ovr-add");
  document.provide("p", "ovr-error");
  document.provide("input", "rt-days");
  document.provide("button", "rt-save");
  document.provide("p", "rt-error");
  document.provide("div", "files-message");
  document.provide("div", "delete-confirm");
  document.provide("div", "loaded-files");

  const sent = [];
  const used = {};
  const fetch = (url, options) => {
    const method = (options && options.method) || "GET";
    const key = method + " " + url;
    const request = { method, url };
    if (options && options.body !== undefined) request.json = JSON.parse(options.body);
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
  const window = {};

  // The settings page of the platform marks its root (owner, UAT of Gate 5): the script opens
  // the screen itself; without the mark it waits to be opened.
  if (scenario.page) document.provide("div", "la-root").setAttribute("data-settings-page", "1");
  new Function("document", "window", "fetch", fs.readFileSync(scriptPath, "utf8"))(document, window, fetch);
  if (!scenario.page) window.KtsSettings.open();
  if (scenario.open === "twice") window.KtsSettings.open();
  await settle();

  const views = [];
  const snapshot = (label) => {
    views.push({
      label,
      percent: document.getElementById("tol-percent").value,
      absolute: document.getElementById("tol-absolute").value,
      tolError: textOf(document.getElementById("tol-error")),
      weightPercent: document.getElementById("wt-percent").value,
      weightKg: document.getElementById("wt-kg").value,
      wtError: textOf(document.getElementById("wt-error")),
      message: textOf(document.getElementById("tol-message")),
      overrides: textOf(document.getElementById("overrides")),
      options: document.getElementById("ovr-charge").children.map((option) => option.getAttribute("value")),
      ovrError: textOf(document.getElementById("ovr-error")),
      rtDays: document.getElementById("rt-days").value,
      rtError: textOf(document.getElementById("rt-error")),
      filesMessage: textOf(document.getElementById("files-message")),
      confirm: textOf(document.getElementById("delete-confirm")),
      files: textOf(document.getElementById("loaded-files")),
      expired: document.body.querySelectorAll("[data-expired]").map((row) => row.getAttribute("data-expired")),
      disabled: ["tol-save", "wt-save", "ovr-add", "ovr-charge", "rt-save"]
        .map((id) => [id, document.getElementById(id).hasAttribute("disabled")])
        .concat(
          document.body
            .querySelectorAll("[data-remove-override]")
            .map((button) => ["remove " + button.getAttribute("data-remove-override"), button.hasAttribute("disabled")])
        )
        .concat(
          document.body
            .querySelectorAll("[data-delete-file]")
            .map((button) => ["delete " + button.getAttribute("data-delete-file"), button.hasAttribute("disabled")])
        )
        .concat(
          ["delete-expired", "confirm-delete", "confirm-cancel"]
            .map((id) => document.getElementById(id))
            .filter(Boolean)
            .map((node) => [node.id, node.hasAttribute("disabled")])
        ),
    });
  };
  snapshot("start");
  for (const [kind, selector, value] of scenario.actions) {
    const target = document.body.querySelector(selector);
    if (!target) throw new Error("nothing to " + kind + ": " + selector + "; sent " + JSON.stringify(sent));
    if (kind === "type") {
      target.value = value;
      target.dispatch("input");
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
  await settle(100);
  snapshot("end");
  process.stdout.write(JSON.stringify({ sent, views, markup: MARKUP }));
}

main().catch((problem) => {
  process.stderr.write(String(problem && problem.stack ? problem.stack : problem));
  process.exit(1);
});
