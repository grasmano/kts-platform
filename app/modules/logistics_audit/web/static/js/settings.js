// The settings screen (R083, R082, R100, R046, R098, R097): the money thresholds the person edits
// without a restart, their exceptions for single invoice lines, the weight thresholds, and the
// loaded files with their deletion and the retention period (backups are the platform's, WP8). Data comes from the JSON API only (R054); texts for people come from the catalogue
// through the page's data-ui-text only (R047). Charge and file names come from customer files and are set as
// text, never as markup. On its own page (the platform settings, owner, UAT of Gate 5) it opens itself.
(function () {
  "use strict";

  function csrfToken() {
    var root = document.getElementById("la-root");
    return (root && root.getAttribute("data-csrf-token")) || "";
  }

  var text = JSON.parse(document.body.getAttribute("data-ui-text"));
  var language = document.documentElement.getAttribute("lang") || "ru";

  var percentInput = document.getElementById("tol-percent");
  var absoluteInput = document.getElementById("tol-absolute");
  var saveButton = document.getElementById("tol-save");
  var tolError = document.getElementById("tol-error");
  var weightPercent = document.getElementById("wt-percent");
  var weightKg = document.getElementById("wt-kg");
  var weightSave = document.getElementById("wt-save");
  var weightError = document.getElementById("wt-error");
  var messageBox = document.getElementById("tol-message");
  var overridesBox = document.getElementById("overrides");
  var chargeSelect = document.getElementById("ovr-charge");
  var ovrPercent = document.getElementById("ovr-percent");
  var ovrAbsolute = document.getElementById("ovr-absolute");
  var addButton = document.getElementById("ovr-add");
  var ovrError = document.getElementById("ovr-error");
  var retentionInput = document.getElementById("rt-days");
  var retentionSave = document.getElementById("rt-save");
  var retentionError = document.getElementById("rt-error");
  var filesMessage = document.getElementById("files-message");
  var confirmBox = document.getElementById("delete-confirm");
  var filesBox = document.getElementById("loaded-files");
  var MEGABYTE = 1024 * 1024;
  // Whole days, 1 to 36 500, as the API checks them (R046).
  var DAYS = /^\d{1,5}$/;
  var MAX_DAYS = 36500;
  // The loaded files and the checks as last shown: the confirmation is built from them.
  var shownFiles = [];
  var shownChecks = {};

  // Thresholds as the API checks them (R046): percent 0-100 with up to four decimals, amount
  // not below zero with up to two; a decimal comma is a point.
  var PERCENT = /^\d{1,3}(\.\d{1,4})?$/;
  var AMOUNT = /^\d{1,9}(\.\d{1,2})?$/;
  // Weight thresholds: grams are the finest a person means (R100).
  var KILOGRAMS = /^\d{1,6}(\.\d{1,3})?$/;

  var busy = false;
  // Each opening starts a new generation; an answer to an earlier one is dropped.
  var generation = 0;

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

  function request(method, url, json) {
    var init = { method: method, headers: { Accept: "application/json" } };
    // Every change carries the session's CSRF token (platform, SECURITY_BASELINE §7).
    if (init.method !== "GET") init.headers["x-csrf-token"] = csrfToken();
    if (json !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(json);
    }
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

  function setBusy(value) {
    busy = value;
    [saveButton, weightSave, addButton, chargeSelect, retentionSave].forEach(function (control) {
      setDisabled(control, value);
    });
    [overridesBox, filesBox, confirmBox].forEach(function (box) {
      Array.prototype.slice.call(box.querySelectorAll("button")).forEach(function (button) {
        setDisabled(button, value);
      });
    });
  }

  function normal(value) {
    return String(value || "").trim().replace(",", ".");
  }

  // The reason a pair of thresholds cannot be sent, or null when it can (R046).
  function invalid(percent, absolute) {
    if (!PERCENT.test(percent) || Number(percent) > 100) return t("ui.settings.bad_percent");
    if (!AMOUNT.test(absolute)) return t("ui.settings.bad_absolute");
    return null;
  }

  // --- thresholds (R083, R082) ---------------------------------------------------------------

  function render(body) {
    percentInput.value = body.global.percent;
    absoluteInput.value = body.global.absolute;
    weightPercent.value = body.weight.percent;
    weightKg.value = body.weight.kg;
    overridesBox.textContent = "";
    if (!body.overrides.length) {
      overridesBox.appendChild(el("p", { className: "muted mb-2", text: t("ui.settings.no_overrides") }));
    } else {
      overridesBox.appendChild(
        el("div", { className: "table-responsive" }, [
          el("table", { className: "table table-sm align-middle table-centered mb-2" }, [
            el("thead", {}, [
              el(
                "tr",
                {},
                [t("ui.settings.col_charge"), t("ui.settings.percent"), t("ui.settings.absolute"), ""].map(function (title) {
                  return el("th", { text: title, attrs: { scope: "col" } });
                })
              ),
            ]),
            el(
              "tbody",
              {},
              body.overrides.map(function (item) {
                var remove = el("button", {
                  className: "btn btn-sm btn-link file-remove",
                  text: "×",
                  attrs: {
                    type: "button",
                    "data-remove-override": item.charge,
                    "aria-label": t("ui.settings.remove", { charge: item.charge }),
                    title: t("ui.settings.remove", { charge: item.charge }),
                  },
                });
                remove.addEventListener("click", function () {
                  change("DELETE", { charge: item.charge });
                });
                return el("tr", {}, [
                  el("td", { text: item.charge }),
                  el("td", { text: item.percent }),
                  el("td", { text: item.absolute }),
                  el("td", {}, [remove]),
                ]);
              })
            ),
          ]),
        ])
      );
    }
    // Lines that have their exception already are not offered again.
    var taken = body.overrides.map(function (item) {
      return item.charge;
    });
    chargeSelect.textContent = "";
    chargeSelect.appendChild(el("option", { text: t("ui.settings.choose_charge"), attrs: { value: "" } }));
    body.charges
      .filter(function (charge) {
        return taken.indexOf(charge) === -1;
      })
      .forEach(function (charge) {
        chargeSelect.appendChild(el("option", { text: charge, attrs: { value: charge } }));
      });
    chargeSelect.value = "";
    setBusy(busy);
  }

  // Every change answers with the thresholds as they now are.
  function change(method, json, done, url) {
    if (busy) return;
    setBusy(true);
    say("", "");
    var mine = generation;
    request(method, url || "/api/logistics-audit/settings/tolerances", json)
      .then(
        function (body) {
          if (mine !== generation) return;
          render(body);
          say("success", t("ui.settings.saved"));
          if (done) done();
        },
        function (error) {
          if (mine === generation) say("danger", problemText(error));
        }
      )
      .then(function () {
        setBusy(false);
      });
  }

  saveButton.addEventListener("click", function () {
    var percent = normal(percentInput.value);
    var absolute = normal(absoluteInput.value);
    var reason = invalid(percent, absolute);
    tolError.textContent = reason || "";
    if (reason) return;
    change("PUT", { charge: null, percent: percent, absolute: absolute });
  });

  // Weight thresholds (R100): a weight is flagged only beyond both.
  weightSave.addEventListener("click", function () {
    var percent = normal(weightPercent.value);
    var kg = normal(weightKg.value);
    var reason = null;
    if (!PERCENT.test(percent) || Number(percent) > 100) reason = t("ui.settings.bad_percent");
    else if (!KILOGRAMS.test(kg)) reason = t("ui.settings.bad_kg");
    weightError.textContent = reason || "";
    if (reason) return;
    change("PUT", { percent: percent, kg: kg }, null, "/api/logistics-audit/settings/weight");
  });

  addButton.addEventListener("click", function () {
    var percent = normal(ovrPercent.value);
    var absolute = normal(ovrAbsolute.value);
    var reason = chargeSelect.value ? invalid(percent, absolute) : t("ui.settings.need_charge");
    ovrError.textContent = reason || "";
    if (reason) return;
    change("PUT", { charge: chargeSelect.value, percent: percent, absolute: absolute }, function () {
      ovrPercent.value = "";
      ovrAbsolute.value = "";
    });
  });

  // --- the loaded files and the retention period (R097) --------------------------------------

  function sayFiles(kind, message) {
    filesMessage.textContent = "";
    if (message) filesMessage.appendChild(el("div", { className: "alert alert-" + kind, text: message, attrs: { role: "status" } }));
  }

  function holds(item) {
    if (item.kind === "dpd_invoice") {
      return t("ui.settings.content_invoice", { invoices: item.invoices.join(", "), shipments: item.shipments });
    }
    return t("ui.settings.content_orders", { day: day(item.day), orders: item.orders });
  }

  // Every loaded file, the last loaded first; those older than the period are marked, and one
  // action offers to delete them. Nothing goes without the confirmation.
  function renderFiles(body) {
    shownFiles = body.files;
    shownChecks = {};
    body.analyses.forEach(function (check) {
      shownChecks[check.id] = check.performed_at;
    });
    retentionInput.value = body.retention_days === null ? "" : String(body.retention_days);
    filesBox.textContent = "";
    if (!body.files.length) {
      filesBox.appendChild(el("p", { className: "muted mb-0", text: t("ui.settings.files_none") }));
      return;
    }
    var expired = body.files.filter(function (item) {
      return item.expired;
    });
    if (expired.length) {
      var all = el("button", {
        className: "btn btn-outline-danger btn-sm mb-2",
        text: t("ui.settings.delete_expired", { count: expired.length }),
        attrs: { type: "button", id: "delete-expired" },
      });
      all.addEventListener("click", function () {
        ask(expired);
      });
      filesBox.appendChild(all);
    }
    filesBox.appendChild(
      el("div", { className: "table-responsive" }, [
        el("table", { className: "table table-sm align-middle table-centered mb-0" }, [
          el("thead", {}, [
            el(
              "tr",
              {},
              ["ui.settings.files_col_name", "ui.settings.files_col_kind", "ui.settings.files_col_loaded", "ui.settings.files_col_content", "ui.settings.files_col_checks", null].map(
                function (key) {
                  return el("th", { text: key ? t(key) : "", attrs: { scope: "col" } });
                }
              )
            ),
          ]),
          el(
            "tbody",
            {},
            body.files.map(function (item) {
              var remove = el("button", {
                className: "btn btn-sm btn-link file-remove",
                text: "×",
                attrs: {
                  type: "button",
                  "data-delete-file": String(item.id),
                  "aria-label": t("ui.settings.delete_file", { name: item.name }),
                  title: t("ui.settings.delete_file", { name: item.name }),
                },
              });
              remove.addEventListener("click", function () {
                ask([item]);
              });
              var loaded = [el("span", { text: moment(item.imported_at) })];
              if (item.expired) loaded.push(el("span", { className: "badge text-bg-warning ms-1", text: t("ui.settings.expired_mark") }));
              var row = el("tr", { className: item.expired ? "table-warning" : "" }, [
                el("td", { text: item.name }),
                el("td", { text: t(item.kind === "dpd_invoice" ? "ui.settings.kind_invoice" : "ui.settings.kind_orders") }),
                el("td", {}, loaded),
                el("td", { text: holds(item) }),
                el("td", { text: String(item.analyses.length) }),
                el("td", {}, [remove]),
              ]);
              if (item.expired) row.setAttribute("data-expired", String(item.id));
              return row;
            })
          ),
        ]),
      ])
    );
    setBusy(busy);
  }

  // The confirmation names the files, what goes with them, every check that used them, and
  // that backups made earlier keep the data (owner, 30.09.2026).
  function ask(files) {
    sayFiles("", "");
    confirmBox.textContent = "";
    var shipments = 0;
    var orders = 0;
    var checks = [];
    files.forEach(function (item) {
      shipments += item.shipments;
      orders += item.orders;
      item.analyses.forEach(function (id) {
        if (checks.indexOf(id) === -1) checks.push(id);
      });
    });
    checks.sort(function (a, b) {
      return a - b;
    });
    var names = files
      .map(function (item) {
        return item.name;
      })
      .join(", ");
    var checksText = checks.length
      ? t("ui.settings.confirm_checks", {
          checks: checks
            .map(function (id) {
              return t("ui.settings.confirm_check", { id: id, date: shownChecks[id] ? moment(shownChecks[id]) : "—" });
            })
            .join(", "),
        })
      : t("ui.settings.confirm_no_checks");
    var yes = el("button", {
      className: "btn btn-danger btn-sm",
      text: t("ui.settings.confirm_delete"),
      attrs: { type: "button", id: "confirm-delete" },
    });
    var no = el("button", {
      className: "btn btn-link btn-sm",
      text: t("ui.settings.confirm_cancel"),
      attrs: { type: "button", id: "confirm-cancel" },
    });
    no.addEventListener("click", function () {
      confirmBox.textContent = "";
    });
    yes.addEventListener("click", function () {
      deleteFiles(
        files.map(function (item) {
          return item.id;
        })
      );
    });
    confirmBox.appendChild(
      el("div", { className: "alert alert-warning", attrs: { role: "alertdialog" } }, [
        el("p", { className: "fw-semibold mb-1", text: t("ui.settings.confirm_title") }),
        el("p", { className: "mb-1", text: t("ui.settings.confirm_files", { names: names }) }),
        el("p", { className: "mb-1", text: t("ui.settings.confirm_data", { shipments: shipments, orders: orders }) }),
        el("p", { className: "mb-1", text: checksText }),
        el("p", { className: "mb-2", text: t("ui.settings.confirm_backups") }),
        el("div", { className: "d-flex flex-wrap gap-2" }, [yes, no]),
      ])
    );
    setBusy(busy);
  }

  function filesChange(method, url, json, done) {
    if (busy) return;
    setBusy(true);
    sayFiles("", "");
    retentionError.textContent = "";
    var mine = generation;
    request(method, url, json)
      .then(
        function (body) {
          if (mine !== generation) return;
          confirmBox.textContent = "";
          renderFiles(body);
          done(body);
        },
        function (error) {
          if (mine === generation) sayFiles("danger", problemText(error));
        }
      )
      .then(function () {
        setBusy(false);
      });
  }

  function deleteFiles(ids) {
    filesChange("DELETE", "/api/logistics-audit/settings/files", { files: ids }, function (body) {
      sayFiles("success", t("ui.settings.deleted", { files: body.deleted.files, analyses: body.deleted.analyses }));
    });
  }

  retentionSave.addEventListener("click", function () {
    var days = String(retentionInput.value || "").trim();
    var valid = days === "" || (DAYS.test(days) && Number(days) >= 1 && Number(days) <= MAX_DAYS);
    retentionError.textContent = valid ? "" : t("ui.settings.retention_bad");
    if (!valid) return;
    filesChange("PUT", "/api/logistics-audit/settings/retention", { days: days }, function (body) {
      sayFiles("success", t(body.retention_days === null ? "ui.settings.retention_cleared" : "ui.settings.retention_saved"));
    });
  });

  // --- opening the tab -----------------------------------------------------------------------

  function open() {
    generation += 1;
    var mine = generation;
    say("", "");
    tolError.textContent = "";
    weightError.textContent = "";
    ovrError.textContent = "";
    retentionError.textContent = "";
    sayFiles("", "");
    confirmBox.textContent = "";
    request("GET", "/api/logistics-audit/settings/files").then(
      function (body) {
        if (mine === generation) renderFiles(body);
      },
      function (error) {
        if (mine === generation) sayFiles("danger", problemText(error));
      }
    );
    request("GET", "/api/logistics-audit/settings/tolerances").then(
      function (body) {
        if (mine === generation) render(body);
      },
      function (error) {
        if (mine === generation) say("danger", problemText(error));
      }
    );
  }

  window.KtsSettings = { open: open };
  var root = document.getElementById("la-root");
  if (root && root.getAttribute("data-settings-page") === "1") open();
})();
