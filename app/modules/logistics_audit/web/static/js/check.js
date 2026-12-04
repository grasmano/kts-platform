// The "Check" part of the screen (R108, R026, R028, R046): the person drops or picks files, the
// program tells an invoice from an order file by itself, a file added by mistake is removed with
// its cross, and "Check" analyses exactly the files on the lists (owner, 28.09.2026). Data comes
// from the JSON API only (R054); texts for people come from the catalogue through the page's data-ui-text only
// (R047). File names come from the person's disk and are set as text, never as markup. The
// screen script shows the analysis a check has saved (window.KtsScreen.showCheck).
(function () {
  "use strict";

  function csrfToken() {
    var root = document.getElementById("la-root");
    return (root && root.getAttribute("data-csrf-token")) || "";
  }

  var text = JSON.parse(document.body.getAttribute("data-ui-text"));
  var language = document.documentElement.getAttribute("lang") || "ru";

  var zone = document.getElementById("drop-zone");
  var chooseButton = document.getElementById("choose-files");
  var input = document.getElementById("file-input");
  var loadingBox = document.getElementById("loading-files");
  var invoiceBox = document.getElementById("invoice-files");
  var orderBox = document.getElementById("order-files");
  var daysBox = document.getElementById("order-days");
  var rejectedBox = document.getElementById("rejected-files");
  var checkButton = document.getElementById("check-button");
  var hintBox = document.getElementById("check-hint");
  var messageBox = document.getElementById("check-message");

  // Files on the lists, in the order they were added: { key, name, state, answer, error }.
  // state: "loading", then "ready" or "rejected".
  var entries = [];
  var nextKey = 0;
  // Uploads still to send, one after another; the import takes one file at a time anyway.
  var queue = Promise.resolve();
  var loading = 0;
  var checking = false;
  // A month of order files folds into one line in the narrow column (R116); opened on request.
  var FOLD_ORDERS_OVER = 3;
  var ordersOpen = false;

  // --- helpers (the same small ones as screen.js; each script stands alone) ------------------

  function t(key, params) {
    var template = text[key];
    if (template === undefined || template === null) return key;
    return template.replace(/\{(\w+)\}/g, function (whole, name) {
      var value = params ? params[name] : undefined;
      return value === undefined || value === null ? whole : String(value);
    });
  }

  function el(tag, options, children) {
    var node = document.createElement(tag);
    var settings = options || {};
    if (settings.className) node.className = settings.className;
    if (settings.text !== undefined && settings.text !== null) node.textContent = String(settings.text);
    if (settings.attrs) {
      Object.keys(settings.attrs).forEach(function (name) {
        node.setAttribute(name, settings.attrs[name]);
      });
    }
    (children || []).forEach(function (child) {
      if (child) node.appendChild(child);
    });
    return node;
  }

  function day(iso) {
    if (!iso) return "—";
    var parts = iso.split("-");
    // DD.MM.YYYY in every language, as on the platform's screens (owner, 04.12.2026).
    return parts.length === 3 ? parts[2] + "." + parts[1] + "." + parts[0] : iso;
  }

  function moment(iso) {
    var value = new Date(iso);
    if (isNaN(value.getTime())) return iso;
    return value.toLocaleString("ru-RU" /* DD.MM.YYYY, HH:MM in every language */, { dateStyle: "short", timeStyle: "short" });
  }

  function request(method, url, options) {
    var init = { method: method, headers: { Accept: "application/json" } };
    // Every change carries the session's CSRF token (platform, SECURITY_BASELINE §7).
    if (init.method !== "GET") init.headers["x-csrf-token"] = csrfToken();
    if (options && options.json !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(options.json);
    }
    if (options && options.form) init.body = options.form;
    return fetch(url, init).then(function (response) {
      return response.json().then(
        function (body) {
          if (!response.ok) throw (body && body.error) || {};
          return body;
        },
        function () {
          throw {};
        }
      );
    });
  }

  // Text, hint and code of a refusal: the code is what the operator quotes (R045).
  function problemText(error) {
    if (!error || !error.message) return t("ui.common.failed");
    var parts = [error.message];
    if (error.hint) parts.push(error.hint);
    if (error.code) parts.push(t("ui.common.error_code", { code: error.code }));
    return parts.join(" ");
  }

  function say(kind, message) {
    messageBox.textContent = "";
    if (message) messageBox.appendChild(el("div", { className: "alert alert-" + kind, text: message, attrs: { role: "status" } }));
  }

  function setDisabled(control, value) {
    if (value) control.setAttribute("disabled", "disabled");
    else control.removeAttribute("disabled");
  }

  function busy() {
    return loading > 0 || checking;
  }

  function ready(kind) {
    return entries.filter(function (entry) {
      return entry.state === "ready" && entry.answer.kind === kind;
    });
  }

  // --- the lists -------------------------------------------------------------------------------

  function removeButton(entry) {
    var button = el("button", {
      className: "btn btn-sm btn-link file-remove",
      text: "×",
      attrs: {
        type: "button",
        "data-remove": String(entry.answer.id),
        title: t("ui.check.remove", { name: entry.name }),
        "aria-label": t("ui.check.remove", { name: entry.name }),
      },
    });
    button.addEventListener("click", function () {
      if (busy()) return;
      entries = entries.filter(function (item) {
        return item !== entry;
      });
      say("", "");
      render();
    });
    return button;
  }

  function fileLine(entry, main, note) {
    return el("li", { className: "file-item d-flex align-items-start gap-2" }, [
      el("div", { className: "flex-grow-1" }, [
        el("div", { text: main }),
        note ? el("div", { className: "file-item__note", text: note }) : null,
      ]),
      removeButton(entry),
    ]);
  }

  function invoiceLine(entry) {
    var answer = entry.answer;
    var note = answer.replaces
      ? t("ui.check.new_version", { date: moment(answer.replaces.imported_at), name: answer.replaces.name })
      : null;
    // The carrier the program recognised the file as (R115).
    var carrier = String(answer.carrier || "").toUpperCase();
    return fileLine(
      entry,
      // The file's number as E2043 names it, when two versions of one invoice are chosen.
      t("ui.check.invoice_item", { file: answer.id, name: entry.name, invoices: answer.invoices.join(", "), carrier: carrier }),
      note
    );
  }

  function orderLine(entry) {
    var answer = entry.answer;
    // A day not taken from the name is approximate, and says so (R105).
    var dayText = day(answer.day);
    if (answer.day_source && answer.day_source !== "name") dayText += " (" + t("ui.orders.source." + answer.day_source) + ")";
    return fileLine(entry, t("ui.check.order_item", { name: entry.name, day: dayText, orders: answer.orders }), null);
  }

  // --- the order days (R019, owner 29.09.2026) ------------------------------------------------

  function nextDay(iso) {
    var value = new Date(iso + "T00:00:00Z");
    value.setUTCDate(value.getUTCDate() + 1);
    return value.toISOString().slice(0, 10);
  }

  // Which days the chosen order files cover, the days between without one, and whether they
  // reach the invoice's service period: shown before the check, while a file can still be added.
  function renderDays() {
    daysBox.textContent = "";
    var days = ready("company_orders")
      .map(function (entry) {
        return entry.answer.day;
      })
      .filter(Boolean)
      .sort();
    if (!days.length) return;
    var first = days[0];
    var last = days[days.length - 1];
    var lines = [t("ui.check.days", { first: day(first), last: day(last) })];
    var missing = [];
    for (var current = nextDay(first); current < last; current = nextDay(current)) {
      if (days.indexOf(current) === -1) missing.push(day(current));
    }
    if (missing.length) lines.push(t("ui.check.days_missing", { days: missing.join(", ") }));
    var starts = ready("dpd_invoice")
      .map(function (entry) {
        return entry.answer.service_from;
      })
      .filter(Boolean)
      .sort();
    var ends = ready("dpd_invoice")
      .map(function (entry) {
        return entry.answer.service_to;
      })
      .filter(Boolean)
      .sort();
    if (starts.length && first > starts[0]) {
      lines.push(t("ui.check.days_before", { start: day(starts[0]), first: day(first) }));
    }
    if (ends.length && last < ends[ends.length - 1]) {
      lines.push(t("ui.check.days_after", { end: day(ends[ends.length - 1]), last: day(last) }));
    }
    lines.forEach(function (line) {
      daysBox.appendChild(el("p", { className: "muted mb-1", text: line }));
    });
  }

  function renderOrders() {
    var orders = ready("company_orders");
    if (orders.length <= FOLD_ORDERS_OVER) {
      list(orderBox, orders, "ui.check.no_orders", orderLine);
      return;
    }
    orderBox.textContent = "";
    var toggle = el("button", {
      className: "btn btn-sm btn-link px-1 orders-toggle",
      text: t(ordersOpen ? "ui.check.orders_hide" : "ui.check.orders_show"),
      attrs: { type: "button", "aria-expanded": ordersOpen ? "true" : "false" },
    });
    toggle.addEventListener("click", function () {
      ordersOpen = !ordersOpen;
      renderOrders();
      updateControls();
    });
    orderBox.appendChild(
      el("div", { className: "d-flex align-items-center" }, [
        el("span", { text: t("ui.check.orders_folded", { count: orders.length }) }),
        toggle,
      ])
    );
    if (ordersOpen) orderBox.appendChild(el("ul", { className: "file-list list-unstyled mb-0" }, orders.map(orderLine)));
  }

  function list(box, items, emptyKey, line) {
    box.textContent = "";
    if (!items.length) {
      box.appendChild(el("p", { className: "muted mb-0", text: t(emptyKey) }));
      return;
    }
    box.appendChild(el("ul", { className: "file-list list-unstyled mb-0" }, items.map(line)));
  }

  function render() {
    loadingBox.textContent = "";
    entries
      .filter(function (entry) {
        return entry.state === "loading";
      })
      .forEach(function (entry) {
        loadingBox.appendChild(el("div", { className: "muted", text: t("ui.check.loading", { name: entry.name }) }));
      });
    list(invoiceBox, ready("dpd_invoice"), "ui.check.no_invoices", invoiceLine);
    renderOrders();
    renderDays();

    var rejected = entries.filter(function (entry) {
      return entry.state === "rejected";
    });
    rejectedBox.textContent = "";
    if (rejected.length) {
      var dismiss = el("button", {
        className: "btn btn-sm btn-link px-0 file-remove rejected-dismiss",
        text: "×",
        attrs: { type: "button", "aria-label": t("ui.check.rejected") },
      });
      dismiss.addEventListener("click", function () {
        entries = entries.filter(function (entry) {
          return entry.state !== "rejected";
        });
        render();
      });
      rejectedBox.appendChild(
        el("div", { className: "alert alert-danger mb-0" }, [
          el("div", { className: "d-flex justify-content-between align-items-start" }, [
            el("strong", { text: t("ui.check.rejected") }),
            dismiss,
          ]),
          el(
            "ul",
            { className: "mb-0" },
            rejected.map(function (entry) {
              return el("li", { text: t("ui.check.rejected_item", { name: entry.name, problem: problemText(entry.error) }) });
            })
          ),
        ])
      );
    }
    updateControls();
  }

  // "Check" needs an invoice; order files are optional, but without them the weight is not
  // checked, and the hint says so before anything is sent (R046).
  function updateControls() {
    var invoices = ready("dpd_invoice").length;
    var working = busy();
    setDisabled(checkButton, working || invoices === 0);
    setDisabled(chooseButton, working);
    Array.prototype.slice.call(document.body.querySelectorAll("[data-remove]")).forEach(function (button) {
      setDisabled(button, working);
    });
    checkButton.textContent = t(checking ? "ui.check.running" : "ui.check.button");
    var hint = "";
    if (loading > 0) hint = t("ui.check.wait_loading");
    else if (!invoices) hint = t("ui.check.need_invoice");
    else if (!ready("company_orders").length) hint = t("ui.check.without_orders");
    hintBox.textContent = hint;
  }

  // --- adding files (R026, R027) -------------------------------------------------------------

  function addFiles(files) {
    if (checking || !files.length) return;
    say("", "");
    files.forEach(function (file) {
      nextKey += 1;
      var entry = { key: nextKey, name: file.name, state: "loading", answer: null, error: null };
      entries.push(entry);
      loading += 1;
      queue = queue.then(function () {
        return upload(entry, file);
      });
    });
    render();
  }

  function upload(entry, file) {
    var data = new FormData();
    // No kind: the program tells an invoice from an order file itself (R108).
    data.append("file", file);
    return request("POST", "/api/logistics-audit/imports", { form: data })
      .then(
        function (body) {
          // The entry may have gone from the list meanwhile; then its answer is dropped.
          if (entries.indexOf(entry) === -1) return;
          var same = entries.filter(function (item) {
            return item !== entry && item.state === "ready" && item.answer.id === body.id;
          });
          if (same.length) {
            // The same file twice is one file on the list (R027).
            entries = entries.filter(function (item) {
              return item !== entry;
            });
            say("secondary", t("ui.check.already", { name: entry.name }));
            return;
          }
          entry.state = "ready";
          entry.answer = body;
        },
        function (error) {
          if (entries.indexOf(entry) === -1) return;
          entry.state = "rejected";
          entry.error = error;
        }
      )
      .then(function () {
        loading -= 1;
        render();
      });
  }

  chooseButton.addEventListener("click", function () {
    if (!busy()) input.click();
  });

  input.addEventListener("change", function () {
    var files = Array.prototype.slice.call(input.files || []);
    addFiles(files);
    // The same files may be picked again later.
    input.value = "";
  });

  zone.addEventListener("dragover", function (event) {
    event.preventDefault();
    zone.classList.add("drop-zone--over");
  });
  zone.addEventListener("dragleave", function () {
    zone.classList.remove("drop-zone--over");
  });
  zone.addEventListener("drop", function (event) {
    event.preventDefault();
    zone.classList.remove("drop-zone--over");
    var files = event.dataTransfer ? Array.prototype.slice.call(event.dataTransfer.files || []) : [];
    addFiles(files);
  });

  // --- check (R108, R084) --------------------------------------------------------------------

  checkButton.addEventListener("click", function () {
    if (busy() || !ready("dpd_invoice").length) return;
    var files = entries
      .filter(function (entry) {
        return entry.state === "ready";
      })
      .map(function (entry) {
        return entry.answer.id;
      });
    checking = true;
    say("", "");
    render();
    request("POST", "/api/logistics-audit/analyses", { json: { files: files } })
      .then(
        function (body) {
          say("success", t("ui.check.done", { invoices: body.invoices.join(", ") }));
          if (window.KtsScreen) window.KtsScreen.showCheck(body.analysis_id);
        },
        function (error) {
          say("danger", problemText(error));
        }
      )
      .then(function () {
        checking = false;
        render();
      });
  });

  // --- kept over a change of language (R125) ---------------------------------------------------

  // The language switch reloads the page (app.js); the files taken are kept for that one reload,
  // in this tab of the browser. Any other opening starts empty (R108).
  var KEEP_KEY = "kts.keep.check";

  function keepForLanguage() {
    var taken = entries
      .filter(function (entry) {
        return entry.state === "ready";
      })
      .map(function (entry) {
        return { name: entry.name, answer: entry.answer };
      });
    try {
      window.sessionStorage.setItem(KEEP_KEY, JSON.stringify(taken));
    } catch (error) {
      // Not kept: the page opens empty in the other language.
    }
  }

  function restoreKept() {
    var kept = null;
    try {
      var saved = window.sessionStorage.getItem(KEEP_KEY);
      window.sessionStorage.removeItem(KEEP_KEY);
      kept = saved ? JSON.parse(saved) : null;
    } catch (error) {
      kept = null;
    }
    if (!Array.isArray(kept)) return;
    kept.forEach(function (item) {
      if (!item || !item.answer || typeof item.name !== "string") return;
      nextKey += 1;
      entries.push({ key: nextKey, name: item.name, state: "ready", answer: item.answer, error: null });
    });
  }

  window.KtsKeepers = window.KtsKeepers || [];
  window.KtsKeepers.push(keepForLanguage);
  restoreKept();
  render();
})();
