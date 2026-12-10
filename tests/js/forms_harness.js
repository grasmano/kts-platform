// Runs the forms script (app/core/web/static/js/forms.js) against hand-made browser stubs and
// prints, as JSON, what it did in one scenario. tests/unit/test_web_forms.py drives it.
"use strict";

const fs = require("fs");

const [scriptPath, scenario] = process.argv.slice(2);
const source = fs.readFileSync(scriptPath, "utf8");

const TEXT = {
  "ui.date.placeholder": "DD.MM.YYYY",
  "ui.date.pick": "PICK",
  "ui.date.invalid": "INVALID",
  "ui.date.range": "RANGE",
  "ui.flash.close": "CLOSE",
};

// A small element: what the script reads and writes, nothing more.
class Element {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attrs };
    this.children = [];
    this.parentNode = null;
    this.listeners = {};
    this.classes = new Set((attrs.class || "").split(" ").filter(Boolean));
    this.value = attrs.value || "";
    this.required = "required" in attrs;
    this.min = attrs.min || "";
    this.max = attrs.max || "";
    this.id = attrs.id || "";
    this.hidden = false;
    this.validity = "";
    this.rect = { bottom: 1000 };
    this.picked = 0;
    const self = this;
    this.classList = {
      add: (...names) => names.forEach((n) => self.classes.add(n)),
      contains: (name) => self.classes.has(name),
    };
  }
  set className(value) {
    this.classes = new Set(value.split(" ").filter(Boolean));
  }
  get className() {
    return [...this.classes].join(" ");
  }
  getAttribute(name) {
    return name in this.attrs ? this.attrs[name] : null;
  }
  setAttribute(name, value) {
    this.attrs[name] = String(value);
  }
  hasAttribute(name) {
    return name in this.attrs;
  }
  removeAttribute(name) {
    delete this.attrs[name];
    if (name === "id") this.id = "";
  }
  addEventListener(type, handler) {
    this.listeners[type] = handler;
  }
  appendChild(child) {
    if (child.parentNode) child.parentNode.children.splice(child.parentNode.children.indexOf(child), 1);
    child.parentNode = this;
    this.children.push(child);
    return child;
  }
  insertBefore(child, before) {
    child.parentNode = this;
    this.children.splice(this.children.indexOf(before), 0, child);
    return child;
  }
  remove() {
    if (this.parentNode) this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
    this.parentNode = null;
  }
  cloneNode() {
    const copy = new Element(this.tagName, this.attrs);
    copy.classes = new Set(this.classes);
    copy.textContent = this.textContent;
    return copy;
  }
  getBoundingClientRect() {
    return this.rect;
  }
  setCustomValidity(message) {
    this.validity = message;
  }
  showPicker() {
    this.picked += 1;
  }
  focus() {}
}

function load({ dates = [], alerts = [], stored = {}, path = "/catalog/reference", scrollY = 0 }) {
  const body = new Element("body", { "data-ui-text": JSON.stringify(TEXT) });
  const header = new Element("header");
  header.rect = { bottom: 60 };
  const listeners = {};
  const timers = [];
  const scrolled = [];
  const document = {
    body,
    addEventListener: (type, handler) => {
      listeners[type] = handler;
    },
    querySelector: (selector) => (selector === ".header" ? header : null),
    querySelectorAll: (selector) =>
      selector === 'input[type="date"]' ? dates : selector.includes(".alert") ? alerts : [],
    createElement: (tag) => new Element(tag),
    createElementNS: (ns, tag) => new Element(tag),
  };
  const window = {
    location: { pathname: path, href: "http://test" + path },
    scrollY,
    // The script scrolls at once ({top, behavior: "instant"}); a bare (x, y) is recorded too.
    scrollTo: (a, b) => scrolled.push(typeof a === "object" ? [a.top, a.behavior] : [b, "smooth?"]),
    setTimeout: (handler, delay) => {
      timers.push({ handler, delay });
      return timers.length;
    },
    sessionStorage: {
      getItem: (key) => (key in stored ? stored[key] : null),
      setItem: (key, value) => {
        stored[key] = value;
      },
      removeItem: (key) => {
        delete stored[key];
      },
    },
  };
  new Function("document", "window", "URL", source)(document, window, URL);
  return { window, document, body, listeners, timers, scrolled, stored };
}

function dateInput(attrs) {
  const cell = new Element("div");
  const input = new Element("input", { type: "date", ...attrs });
  cell.appendChild(input);
  return { cell, input };
}

function type(field, value) {
  field.value = value;
  field.listeners.input();
  field.listeners.change();
}

const scenarios = {
  conversions() {
    const { window } = load({});
    const d = window.KtsDates;
    return {
      iso: ["02.12.2026", "2.12.2026", "2/12/2026", "29.02.2024", "29.02.2026", "31.04.2026", "12.2026", "2026-12-02", "", "02.12.0206", "01.01.1900"].map(
        (v) => d.toIso(v)
      ),
      shown: ["2026-12-02", "", null, "02.12.2026"].map((v) => d.toShown(v)),
    };
  },
  field() {
    const { cell, input } = dateInput({
      class: "form-control form-control-sm",
      name: "confirmed_on",
      max: "2026-12-04",
      value: "2026-11-30",
      "aria-label": "Confirmed on",
      id: "confirmed",
      required: "",
    });
    load({ dates: [input] });
    const field = cell.children[0];
    const group = field.children[0];
    const [shown, button] = group.children;
    const result = {
      layout: [field.className, group.className, field.children.length, field.children[1] === input],
      shown: [shown.value, shown.getAttribute("aria-label"), shown.id, shown.required, shown.placeholder],
      native: [input.name || input.getAttribute("name"), input.required, input.id, input.tabIndex, input.getAttribute("aria-hidden")],
      button: [button.getAttribute("aria-label"), button.hidden],
      steps: [],
    };
    for (const value of ["2.12.2026", "31.02.2026", "05.12.2026", "", "abc"]) {
      type(shown, value);
      result.steps.push([value, shown.value, input.value, shown.validity]);
    }
    input.value = "2026-10-01";
    input.listeners.change();
    result.picked = [shown.value, shown.validity];
    // A year before 1900 from the calendar is refused as a typed one is (review of Gate 5).
    result.min = input.min;
    input.value = "1899-01-01";
    input.listeners.change();
    result.pickedEarly = [shown.value, input.value, shown.validity];
    // A year of five digits from the calendar: shown as it came and refused, not a cleared field.
    input.value = "10000-01-01";
    input.listeners.change();
    result.pickedLate = [shown.value, input.value, shown.validity];
    // Cleared in the calendar: an empty field, no error.
    input.value = "";
    input.listeners.change();
    result.cleared = [shown.value, input.value, shown.validity];
    button.listeners.click();
    shown.listeners.keydown({ altKey: true, key: "ArrowDown", preventDefault() {} });
    result.pickerOpened = input.picked;
    return result;
  },
  noPicker() {
    const { input } = dateInput({ class: "form-control" });
    input.showPicker = undefined;
    load({ dates: [input] });
    const group = input.parentNode.children[0];
    return { small: group.className, buttonHidden: group.children[1].hidden };
  },
  submit() {
    const results = {};
    const cases = {
      post: [new Element("form", { method: "post", action: "/catalog/warehouses/role" }), false],
      get: [new Element("form", { method: "get", action: "/admin/audit" }), false],
      prevented: [new Element("form", { method: "post", action: "/x" }), true],
      markedOff: [new Element("form", { method: "post", action: "/x", "data-keep-place": "off" }), false],
      accessToken: [new Element("form", { method: "post", action: "/access/secret-token" }), false],
      login: [new Element("form", { method: "post", action: "/login/mfa" }), false],
    };
    for (const [name, [form, prevented]] of Object.entries(cases)) {
      const { listeners, stored } = load({ scrollY: 1234 });
      listeners.submit({ target: form, defaultPrevented: prevented });
      results[name] = stored["kts.scroll"] ? JSON.parse(stored["kts.scroll"]) : null;
    }
    return results;
  },
  restore() {
    const results = {};
    const now = Date.now();
    const entry = (page, action, at) => JSON.stringify({ page, action, y: 900, at });
    const success = new Element("div", { class: "alert alert-success", role: "status" });
    success.textContent = "Saved";
    success.rect = { bottom: 40 }; // above the header's bottom (60): out of sight
    const visible = new Element("div", { class: "alert alert-danger" });
    visible.rect = { bottom: 300 };
    // A long list out of sight that must not float (data-no-float).
    const list = new Element("div", { class: "alert alert-danger", "data-no-float": "" });
    list.textContent = "Reasons";
    list.rect = { bottom: 30 };
    const cases = {
      samePage: [entry("/catalog/reference", "/catalog/warehouses/role", now), "/catalog/reference"],
      errorAtAction: [entry("/catalog/reference", "/catalog/warehouses/role", now), "/catalog/warehouses/role"],
      otherPage: [entry("/catalog/reference", "/catalog/warehouses/role", now), "/admin/users"],
      stale: [entry("/catalog/reference", "/x", now - 120000), "/catalog/reference"],
    };
    for (const [name, [value, path]] of Object.entries(cases)) {
      const stored = { "kts.scroll": value };
      const { scrolled, body, timers } = load({ stored, path, alerts: [success, visible, list] });
      const flash = body.children.find((c) => c.classList.contains("flash"));
      results[name] = {
        scrolled,
        left: "kts.scroll" in stored,
        flash: flash ? flash.children.map((c) => [c.className, c.textContent, c.children[0].getAttribute("aria-label")]) : null,
        timers: timers.map((t) => t.delay),
      };
      if (flash) {
        flash.children[0].children[0].listeners.click();
        results[name].afterClose = flash.children.length;
      }
    }
    return results;
  },
};

process.stdout.write(JSON.stringify(scenarios[scenario]()));
