// Forms of every page: back to the row just saved, and date fields as DD.MM.YYYY (owner, first
// setup 04.12.2026). Texts come from the body's data-ui-text, like the shell script's
// (SECURITY_BASELINE §7: no inline <script>). tests/unit/test_web_forms.py runs it in Node.
(function () {
  "use strict";

  var text = JSON.parse(document.body.getAttribute("data-ui-text"));

  // --- after saving: back to the same place -------------------------------------------------
  // A form posts, the server answers with the page again, and the browser shows its top: on a
  // long settings page the row just saved is out of sight (owner, 04.12.2026). The scroll
  // position is kept for that one answer; the page's message, now above the view, is shown
  // floating so it is not missed.

  var SCROLL_KEY = "kts.scroll";
  var SCROLL_FRESH_MS = 60000;
  var FLASH_SUCCESS_MS = 8000;

  document.addEventListener("submit", function (event) {
    var form = event.target;
    // Only a form the browser really posts: a module script that sends it itself (fetch) cancels
    // the event, and its page does not reload.
    if (event.defaultPrevented || !form || form.tagName !== "FORM") return;
    if ((form.getAttribute("method") || "").toLowerCase() !== "post") return;
    // Sign-in, first access and second-factor forms keep nothing: their address may carry a
    // one-time token (/access/<token>), which must not be copied into the tab's storage (review
    // of Gate 5). The template marks them; the paths are a second guard.
    if (form.getAttribute("data-keep-place") === "off") return;
    var action = new URL(form.getAttribute("action") || "", window.location.href).pathname;
    if (/^\/(access|login|account)(\/|$)/.test(action) || /^\/access\//.test(window.location.pathname)) {
      return;
    }
    try {
      window.sessionStorage.setItem(
        SCROLL_KEY,
        JSON.stringify({
          page: window.location.pathname,
          // The attribute, not form.action: a field named "action" would shadow the property.
          action: action,
          y: window.scrollY,
          at: Date.now(),
        })
      );
    } catch (error) {
      // Storage may be blocked: the answer then opens at its top, as before.
    }
  });

  function takeScroll() {
    var kept = null;
    try {
      kept = JSON.parse(window.sessionStorage.getItem(SCROLL_KEY) || "null");
      window.sessionStorage.removeItem(SCROLL_KEY);
    } catch (error) {
      return null;
    }
    if (!kept || typeof kept.y !== "number" || Date.now() - kept.at > SCROLL_FRESH_MS) return null;
    var here = window.location.pathname;
    return here === kept.page || here === kept.action ? kept.y : null;
  }

  function floatMessages() {
    var header = document.querySelector(".header");
    var top = header ? header.getBoundingClientRect().bottom : 0;
    var hidden = Array.prototype.filter.call(
      document.querySelectorAll("main .alert-success, main .alert-danger"),
      function (alert) {
        // A long list (the reasons approval is refused) stays in its place: a copy would cover
        // the page; its heading floats instead (owner, UAT of Gate 5).
        if (alert.hasAttribute("data-no-float")) return false;
        return alert.getBoundingClientRect().bottom <= top;
      }
    );
    if (!hidden.length) return;
    var box = document.createElement("div");
    box.className = "flash";
    hidden.forEach(function (alert) {
      var copy = alert.cloneNode(true);
      copy.removeAttribute("id");
      copy.classList.add("flash__item", "alert-dismissible");
      var close = document.createElement("button");
      close.type = "button";
      close.className = "btn-close";
      close.setAttribute("aria-label", text["ui.flash.close"]);
      close.addEventListener("click", function () {
        copy.remove();
      });
      copy.appendChild(close);
      box.appendChild(copy);
      if (alert.classList.contains("alert-success")) {
        window.setTimeout(function () {
          copy.remove();
        }, FLASH_SUCCESS_MS);
      }
    });
    document.body.appendChild(box);
  }

  var keptY = takeScroll();
  if (keptY !== null) {
    // At once, not smoothly (Bootstrap sets scroll-behavior: smooth): the messages are measured
    // where the page ends up.
    window.scrollTo({ top: keptY, left: 0, behavior: "instant" });
    floatMessages();
  }

  // --- dates: DD.MM.YYYY whatever the browser's language -----------------------------------
  // The browser's own date field shows the format of its language (mm/dd/yyyy in an English
  // one) and a page cannot change that (owner, 04.12.2026). Each date field becomes a text
  // field "DD.MM.YYYY" with a calendar button; the browser's field stays in the form, hidden,
  // and still sends the ISO date the server reads, so no server check changes. Without the
  // script the browser's field is shown as before.

  function pad(number) {
    return (number < 10 ? "0" : "") + number;
  }

  function toShown(iso) {
    var parts = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || "");
    return parts ? parts[3] + "." + parts[2] + "." + parts[1] : "";
  }

  function toIso(shown) {
    var parts = /^\s*(\d{1,2})[.\/-](\d{1,2})[.\/-](\d{4})\s*$/.exec(shown);
    if (!parts) return null;
    var day = Number(parts[1]);
    var month = Number(parts[2]);
    var year = Number(parts[3]);
    // Four digits from 1900: "02.12.0206" would lose its leading zero on the way to ISO and the
    // browser's field would come out empty, silently clearing an optional date (review of Gate 5).
    if (year < 1900) return null;
    var check = new Date(Date.UTC(year, month - 1, day));
    if (
      check.getUTCFullYear() !== year ||
      check.getUTCMonth() !== month - 1 ||
      check.getUTCDate() !== day
    ) {
      return null; // 31.02 and the like
    }
    return parts[3] + "-" + pad(month) + "-" + pad(day);
  }

  var CALENDAR_SVG =
    "M4 1v2H2v12h12V3h-2V1h-1v2H5V1H4zm-1 5h10v8H3V6zm1 1v2h2V7H4zm3 0v2h2V7H7zm3 0v2h2V7h-2z";

  function calendarIcon() {
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("width", "16");
    svg.setAttribute("height", "16");
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(ns, "path");
    path.setAttribute("d", CALENDAR_SVG);
    path.setAttribute("fill", "currentColor");
    svg.appendChild(path);
    return svg;
  }

  function dateField(native) {
    var small = native.classList.contains("form-control-sm");
    // The browser's field sits beside the group, not in it: Bootstrap rounds only the group's
    // last child, which must be the button.
    var field = document.createElement("div");
    field.className = "date-field";
    var group = document.createElement("div");
    group.className = "input-group" + (small ? " input-group-sm" : "");

    var shown = document.createElement("input");
    shown.type = "text";
    shown.className = "form-control date-field__text";
    shown.inputMode = "numeric";
    shown.autocomplete = "off";
    shown.maxLength = 10;
    shown.placeholder = text["ui.date.placeholder"];
    ["aria-label", "title"].forEach(function (name) {
      if (native.hasAttribute(name)) shown.setAttribute(name, native.getAttribute(name));
    });
    if (native.id) {
      shown.id = native.id; // a <label for> keeps pointing at what people type in
      native.removeAttribute("id");
    }
    shown.required = native.required;
    native.required = false;
    shown.value = toShown(native.value);
    // The calendar offers the same years as typing does (review of Gate 5).
    if (!native.min || native.min < "1900-01-01") native.min = "1900-01-01";

    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-outline-secondary date-field__button";
    button.setAttribute("aria-label", text["ui.date.pick"]);
    button.title = text["ui.date.pick"];
    button.appendChild(calendarIcon());

    native.parentNode.insertBefore(field, native);
    field.appendChild(group);
    group.appendChild(shown);
    group.appendChild(button);
    field.appendChild(native);
    native.classList.add("date-field__native");
    native.tabIndex = -1;
    native.setAttribute("aria-hidden", "true");

    function check() {
      var value = shown.value.trim();
      if (!value) {
        native.value = "";
        shown.setCustomValidity("");
        return;
      }
      var iso = toIso(value);
      if (iso === null) {
        native.value = "";
        shown.setCustomValidity(text["ui.date.invalid"]);
      } else if ((native.min && iso < native.min) || (native.max && iso > native.max)) {
        native.value = "";
        shown.setCustomValidity(text["ui.date.range"]);
      } else {
        native.value = iso;
        shown.setCustomValidity("");
      }
    }

    function pick() {
      try {
        native.showPicker();
      } catch (error) {
        shown.focus(); // no calendar in this browser: typing still works
      }
    }

    shown.addEventListener("input", check);
    shown.addEventListener("change", function () {
      check();
      var iso = toIso(shown.value);
      if (iso !== null) shown.value = toShown(iso); // 2.12.2026 -> 02.12.2026
    });
    shown.addEventListener("keydown", function (event) {
      if (event.altKey && event.key === "ArrowDown") {
        event.preventDefault();
        pick();
      }
    });
    // A date from the calendar goes through the same check as a typed one: a browser may still
    // let a year before 1900 through (review of Gate 5).
    // A value that cannot be shown as DD.MM.YYYY (a year of five digits) stays visible as it came
    // and is refused, never taken for a field cleared on purpose (review of Gate 5).
    native.addEventListener("change", function () {
      shown.value = toShown(native.value) || native.value;
      check();
    });
    button.addEventListener("click", pick);
    if (typeof native.showPicker !== "function") button.hidden = true;
  }

  document.querySelectorAll('input[type="date"]').forEach(dateField);

  // For the tests in Node: the two conversions, nothing that changes the page.
  window.KtsDates = { toIso: toIso, toShown: toShown };
})();
