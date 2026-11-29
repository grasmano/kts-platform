// Runs the shell script (app/core/web/static/js/app.js) against hand-made browser stubs and
// prints, as JSON, what it did in one scenario. tests/unit/test_web_script.py drives it.
// Ported from kts-logistics-auditor tests/js/app_harness.js.
"use strict";

const fs = require("fs");

const [scriptPath, scenario] = process.argv.slice(2);
const source = fs.readFileSync(scriptPath, "utf8");

function element(attrs = {}) {
  return {
    attrs: { ...attrs },
    textContent: "",
    listeners: {},
    children: {},
    getAttribute(name) {
      return name in this.attrs ? this.attrs[name] : null;
    },
    setAttribute(name, value) {
      this.attrs[name] = String(value);
    },
    addEventListener(type, handler) {
      this.listeners[type] = handler;
    },
    querySelector(selector) {
      return this.children[selector];
    },
  };
}

const requested = [];
const answers = {
  healthy: () => Promise.resolve({ ok: true }),
  failing: () => Promise.resolve({ ok: false }),
  offline: () => Promise.reject(new Error("network")),
  // Accepts the connection and never answers, until the request is aborted.
  hanging: (url, options) =>
    new Promise((resolve, reject) => {
      const signal = options && options.signal;
      if (signal) {
        signal.addEventListener("abort", () => reject(new Error("aborted")));
      }
    }),
};

async function main() {
  const statusText = element();
  const status = element();
  status.children[".backend-status__text"] = statusText;
  const toggle = element();
  const english = element({ "data-lang": "en" });
  const root = element({ "data-bs-theme": "light", "data-theme": "light" });
  const body = element();
  body.attrs["data-ui-text"] = JSON.stringify({
    "ui.backend.checking": "CHECKING",
    "ui.backend.ok": "OK",
    "ui.backend.down": "DOWN",
    "ui.backend.unreachable": "UNREACHABLE",
    "ui.theme.dark": "TO-DARK",
    "ui.theme.light": "TO-LIGHT",
  });
  const stored = {};
  const timers = [];
  const document = {
    cookie: "",
    documentElement: root,
    body,
    getElementById: (id) => ({ "backend-status": status, "theme-toggle": toggle })[id],
    querySelectorAll: () => [english],
  };
  let reloaded = false;
  const kept = [];
  const window = {
    // A module's keepers: one that works, one that fails; both run before the reload.
    KtsKeepers: [
      () => kept.push(reloaded ? "after" : "before"),
      () => {
        throw new Error("a broken keeper");
      },
      () => kept.push(reloaded ? "after" : "before"),
    ],
    setInterval: () => 0,
    // Timers fire at once, so a timeout of any length is tested without waiting for it.
    setTimeout: (handler, delay) => {
      timers.push(delay);
      setImmediate(handler);
      return timers.length;
    },
    clearTimeout: () => undefined,
    localStorage: {
      getItem: (key) => (key in stored ? stored[key] : null),
      setItem: (key, value) => {
        stored[key] = value;
      },
    },
    location: {
      reload: () => {
        reloaded = true;
      },
    },
  };
  const fetch = (url, options) => {
    requested.push(url);
    return answers[scenario](url, options);
  };
  new Function("document", "window", "fetch", "AbortController", source)(
    document,
    window,
    fetch,
    AbortController
  );
  await new Promise((resolve) => setTimeout(resolve, 50));
  const result = {
    requested,
    state: status.getAttribute("data-state"),
    text: statusText.textContent,
    timers,
    toggleBefore: toggle.textContent,
    toggleLabelBefore: toggle.getAttribute("aria-label"),
  };
  toggle.listeners.click();
  result.themeAfter = [root.getAttribute("data-bs-theme"), root.getAttribute("data-theme")];
  result.storedTheme = stored.theme;
  result.toggleAfter = toggle.textContent;
  result.toggleLabelAfter = toggle.getAttribute("aria-label");
  result.toggleTitleAfter = toggle.getAttribute("title");
  english.listeners.click();
  result.cookie = document.cookie;
  result.reloaded = reloaded;
  result.kept = kept;
  process.stdout.write(JSON.stringify(result));
}

main();
