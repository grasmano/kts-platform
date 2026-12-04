// The result part of the screen: the "Check" and "History" tabs, the summary, groups of findings,
// their shipments and the shipment card (R108, R087, R007, R086). The page opens empty: the result
// of a check is shown under its files, an earlier analysis only when chosen in the history (owner,
// 28.09.2026). Data comes from the JSON API only (R054); texts for people come from the catalogue
// through the page's data-ui-text only (R047). Everything taken from data is set as text, never as markup:
// charge names, file names and references come from customer files.
(function () {
  "use strict";

  function csrfToken() {
    var root = document.getElementById("la-root");
    return (root && root.getAttribute("data-csrf-token")) || "";
  }

  // Rows a page of a table holds (owner, 30.09.2026, R120); 0 is "all". The choice made last is
  // kept in this browser and holds for every table.
  var PAGE_SIZES = [10, 20, 30, 50, 100, 0];
  var DEFAULT_PAGE_SIZE = 20;
  var PAGE_SIZE_KEY = "kts.pageSize";
  // The technical limit's conclusions as the tab orders them: what needs a look first (R112).
  var CONCLUSION_ORDER = ["unfounded", "doubtful", "no_data", "unverifiable", "founded"];
  // Findings first: what needs a look before what is in order.
  var STATUS_ORDER = [
    "OVERCHARGE",
    "UNDERCHARGE",
    "WEIGHT_DISCREPANCY",
    "UNKNOWN_CHARGE",
    "MISSING_TARIFF",
    "MISSING_DATA",
    "UNVERIFIABLE",
    "OK",
  ];
  // Shown where a value is absent; a sign, not a text.
  var EMPTY = "—";

  var text = JSON.parse(document.body.getAttribute("data-ui-text"));
  var language = document.documentElement.getAttribute("lang") || "ru";
  // analysisId: the analysis on the screen; checkRunId: the last check saved, which the "Check"
  // tab shows; tab: the open tab.
  // view and q: the open tab of the result and the search in it; summary: the open analysis's.
  var state = {
    analysisId: null,
    cardRequest: 0,
    checkRunId: null,
    tab: "check",
    summary: null,
    view: "problems",
    q: "",
    // The filters of "All shipments" (R119): a status and an invoice charge; "" is any.
    status: "",
    charge: "",
    viewGeneration: 0,
    // The tab, search and filters to open an analysis with once, coming back to its tab or after
    // a change of language (R126, R125); otherwise an analysis opens on its problems.
    keptView: null,
  };

  // --- helpers -------------------------------------------------------------------------------

  function t(key, params) {
    var template = text[key];
    if (template === undefined || template === null) return key;
    return template.replace(/\{(\w+)\}/g, function (whole, name) {
      var value = params ? params[name] : undefined;
      return value === undefined || value === null ? whole : String(value);
    });
  }

  // Builds an element; text is always set as text.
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

  function orEmpty(value) {
    return value === null || value === undefined || value === "" ? EMPTY : String(value);
  }

  function day(iso) {
    if (!iso) return EMPTY;
    var parts = iso.split("-");
    // DD.MM.YYYY in every language, as on the platform's screens (owner, 04.12.2026).
    return parts.length === 3 ? parts[2] + "." + parts[1] + "." + parts[0] : iso;
  }

  function moment(iso) {
    var value = new Date(iso);
    if (isNaN(value.getTime())) return iso;
    return value.toLocaleString("ru-RU" /* DD.MM.YYYY, HH:MM in every language */, {
      dateStyle: "short",
      timeStyle: "short",
    });
  }

  function money(value) {
    return value === null || value === undefined ? EMPTY : value + " PLN";
  }

  function badge(status) {
    return el("span", {
      className: "badge status-badge status-" + status.toLowerCase(),
      text: t("ui.status." + status),
      attrs: { title: status },
    });
  }

  // A sign beside a name; its words show on hover and are read out (R118).
  function hint(sign, words, kind) {
    return el("span", {
      className: "hint-icon hint-icon--" + kind,
      text: sign,
      attrs: { title: words, "aria-label": words, role: "img" },
    });
  }

  // A check of the program: its plain name and "?" saying what it compares.
  function ruleName(rule) {
    return el("span", { className: "rule-name" }, [
      el("span", { text: t("ui.rule." + rule) }),
      hint("?", t("ui.rule_hint." + rule), "rule"),
    ]);
  }

  // A charge keeps the carrier's own name, as on the invoice; a known one has its translation
  // beside it. An unknown one has none: a translation is never guessed.
  function chargeName(charge) {
    var key = "ui.charge." + charge;
    var parts = [el("span", { text: charge })];
    if (Object.prototype.hasOwnProperty.call(text, key)) parts.push(hint("ⓘ", text[key], "charge"));
    return el("span", { className: "charge-name" }, parts);
  }

  function statusRank(status) {
    var rank = STATUS_ORDER.indexOf(status);
    return rank === -1 ? STATUS_ORDER.length : rank;
  }

  // Headings are texts, or cells made already (a sortable heading). Data and headings sit in the
  // middle of their columns (R121).
  function table(headers, rows, className) {
    return el("div", { className: "table-responsive" }, [
      el("table", { className: "table table-sm align-middle table-centered " + (className || "") }, [
        el("thead", {}, [
          el(
            "tr",
            {},
            headers.map(function (header) {
              return typeof header === "string" ? el("th", { text: header, attrs: { scope: "col" } }) : header;
            })
          ),
        ]),
        el("tbody", {}, rows),
      ]),
    ]);
  }

  function number(value) {
    return value === null || value === undefined ? null : Number(value);
  }

  // --- tables: pages, rows per page and sorting (R120, R122) ---------------------------------

  function pageSize() {
    try {
      var stored = window.localStorage.getItem(PAGE_SIZE_KEY);
      if (stored !== null && PAGE_SIZES.indexOf(Number(stored)) !== -1) return Number(stored);
    } catch (error) {
      // No storage in this browser: the default holds.
    }
    return DEFAULT_PAGE_SIZE;
  }

  function keepPageSize(size) {
    try {
      window.localStorage.setItem(PAGE_SIZE_KEY, String(size));
    } catch (error) {
      // Not kept; the choice still holds for this table.
    }
  }

  // The page numbers to offer: all of a few, else the first, the last and those around the
  // current one; null is a gap.
  function pageNumbers(current, pages) {
    var numbers = [];
    for (var page = 1; page <= pages; page += 1) {
      if (pages <= 7 || page === 1 || page === pages || Math.abs(page - current) <= 1) numbers.push(page);
      else if (numbers[numbers.length - 1] !== null) numbers.push(null);
    }
    return numbers;
  }

  // Sorted here, for a table that came whole: an empty value last either way, equal values in
  // the order they came.
  function sortHere(items, value, descending) {
    return items
      .map(function (item, index) {
        return { item: item, index: index, value: value(item) };
      })
      .sort(function (a, b) {
        var aEmpty = a.value === null || a.value === undefined;
        var bEmpty = b.value === null || b.value === undefined;
        if (aEmpty || bEmpty) return aEmpty === bEmpty ? a.index - b.index : aEmpty ? 1 : -1;
        var compared =
          typeof a.value === "string" ? a.value.localeCompare(b.value, language) : a.value < b.value ? -1 : a.value > b.value ? 1 : 0;
        return (descending ? -compared : compared) || a.index - b.index;
      })
      .map(function (entry) {
        return entry.item;
      });
  }

  // A table of the result, a page at a time, sorted by the column whose heading was clicked:
  // ascending, then descending (owner, 30.09.2026). options.columns: { label, sort, value } —
  // sort names a sortable column, value(item) is what a whole table sorts by here.
  // options.items: the whole list, paged and sorted here; or options.load(query, done): the
  // server pages and sorts the list and answers done(items, total). options.rows(item, index):
  // the item's row, or its rows. Only the answer to the last choice is drawn.
  function grid(options) {
    var box = el("div", { className: "result-grid" });
    var view = { page: 1, size: pageSize(), sort: null, descending: false, asked: 0 };

    function refresh() {
      view.asked += 1;
      var asked = view.asked;
      if (options.items) {
        var column = options.columns.filter(function (item) {
          return item.sort && item.sort === view.sort;
        })[0];
        var items = column ? sortHere(options.items, column.value, view.descending) : options.items;
        var from = (view.page - 1) * view.size;
        draw(view.size ? items.slice(from, from + view.size) : items, items.length);
        return;
      }
      options.load(
        { page: view.page, size: view.size, sort: view.sort, order: view.descending ? "desc" : "asc" },
        function (items, total) {
          if (asked === view.asked) draw(items, total);
        },
        // Whether this load is still the table's last: a later choice makes it stale.
        function () {
          return asked === view.asked;
        }
      );
    }

    function draw(items, total) {
      box.textContent = "";
      if (!total) {
        box.appendChild(el("p", { className: "muted mb-0", text: t(options.emptyKey || "ui.list.empty") }));
        return;
      }
      var rows = [];
      items.forEach(function (item, index) {
        rows = rows.concat(options.rows(item, index));
      });
      box.appendChild(table(options.columns.map(heading), rows, options.className));
      box.appendChild(pager(total));
    }

    function heading(column) {
      if (!column.sort) return column.label;
      var active = view.sort === column.sort;
      var mark = active ? (view.descending ? " ▼" : " ▲") : "";
      var button = el("button", {
        className: "sort-button",
        text: column.label + mark,
        attrs: { type: "button", "data-sort": column.sort },
      });
      button.addEventListener("click", function () {
        view.descending = active ? !view.descending : false;
        view.sort = column.sort;
        view.page = 1;
        refresh();
      });
      var order = active ? (view.descending ? "descending" : "ascending") : "none";
      return el("th", { attrs: { scope: "col", "aria-sort": order } }, [button]);
    }

    function pageButton(label, page, words, current, disabled) {
      var button = el("button", {
        className: "btn btn-sm page-button " + (current ? "btn-secondary" : "btn-outline-secondary"),
        text: label,
        attrs: { type: "button", "data-page": String(page), "aria-label": words },
      });
      if (current) button.setAttribute("aria-current", "page");
      if (disabled) button.setAttribute("disabled", "disabled");
      button.addEventListener("click", function () {
        if (disabled) return;
        view.page = page;
        refresh();
      });
      return button;
    }

    function pager(total) {
      var pages = view.size ? Math.ceil(total / view.size) : 1;
      var from = view.size ? (view.page - 1) * view.size + 1 : 1;
      var to = view.size ? Math.min(total, view.page * view.size) : total;
      var controls = el("div", { className: "d-flex flex-wrap gap-1 align-items-center" });
      if (pages > 1) {
        controls.appendChild(pageButton("‹", view.page - 1, t("ui.pager.previous"), false, view.page === 1));
        pageNumbers(view.page, pages).forEach(function (page) {
          controls.appendChild(
            page === null
              ? el("span", { className: "muted", text: "…" })
              : pageButton(String(page), page, t("ui.pager.page", { page: page }), page === view.page, false)
          );
        });
        controls.appendChild(pageButton("›", view.page + 1, t("ui.pager.next"), false, view.page === pages));
      }
      var sizes = el(
        "select",
        { className: "form-select form-select-sm w-auto ms-2 page-size", attrs: { "aria-label": t("ui.pager.rows") } },
        PAGE_SIZES.map(function (size) {
          return el("option", { text: size ? String(size) : t("ui.pager.all"), attrs: { value: String(size) } });
        })
      );
      sizes.value = String(view.size);
      sizes.addEventListener("change", function () {
        view.size = Number(sizes.value);
        view.page = 1;
        keepPageSize(view.size);
        refresh();
      });
      controls.appendChild(el("span", { className: "muted ms-2", text: t("ui.pager.rows") }));
      controls.appendChild(sizes);
      return el("div", { className: "list-footer d-flex flex-wrap gap-2 align-items-center justify-content-between" }, [
        el("span", { className: "muted", text: t("ui.pager.shown", { from: from, to: to, total: total }) }),
        controls,
      ]);
    }

    refresh();
    return box;
  }

  // A GET unless ``options.method`` says otherwise; the answer is JSON either way.
  function getJson(url, options) {
    var init = { method: (options && options.method) || "GET", headers: { Accept: "application/json" } };
    // Every change carries the session's CSRF token (platform, SECURITY_BASELINE §7).
    if (init.method !== "GET") init.headers["x-csrf-token"] = csrfToken();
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

  function showError(error) {
    var box = document.getElementById("screen-alert");
    box.textContent = "";
    // Text, hint and code of a refusal: the code is what the operator quotes (R045).
    var parts = error && error.message ? [error.message] : [t("ui.common.failed")];
    if (error && error.message && error.hint) parts.push(error.hint);
    if (error && error.message && error.code) parts.push(t("ui.common.error_code", { code: error.code }));
    box.appendChild(el("div", { className: "alert alert-danger", text: parts.join(" "), attrs: { role: "alert" } }));
  }

  function clearError() {
    document.getElementById("screen-alert").textContent = "";
  }

  // --- tabs, the history and the result (R108, R086) -----------------------------------------

  var select = document.getElementById("analysis-select");
  var resultBox = document.getElementById("result");
  // Before a check the right column says where its result will appear (R116).
  var placeholder = document.getElementById("result-placeholder");

  function updatePlaceholder() {
    hide(placeholder, state.tab !== "check" || !resultBox.hasAttribute("hidden"));
  }
  var tabsBox = document.getElementById("result-tabs");
  var shipmentsBox = document.getElementById("shipments");
  var searchInput = document.getElementById("search-input");
  var searchButton = document.getElementById("search-button");
  var exportLink = document.getElementById("export-link");

  function hide(node, hidden) {
    if (hidden) node.setAttribute("hidden", "hidden");
    else node.removeAttribute("hidden");
  }

  // Nothing of an analysis stays on the screen, and a late answer for it is dropped.
  function clearResult() {
    state.analysisId = null;
    state.summary = null;
    exportLink.removeAttribute("href");
    clearError();
    hide(resultBox, true);
    updatePlaceholder();
    document.getElementById("summary").textContent = "";
    tabsBox.textContent = "";
    clearView();
  }

  function showAnalysis(id) {
    hide(resultBox, false);
    updatePlaceholder();
    return loadAnalysis(String(id));
  }

  // What the check and the history showed last: { analysisId, view, q, status, charge }, opened
  // again on coming back to the tab (owner, 30.09.2026, R126) and after a change of language
  // (R125). Only while the page is open: a new visit starts empty (R108).
  var remembered = { check: null, history: null };

  function rememberShown() {
    if ((state.tab !== "check" && state.tab !== "history") || state.analysisId === null) return;
    remembered[state.tab] = {
      analysisId: state.analysisId,
      view: state.view,
      q: state.q,
      status: state.status,
      charge: state.charge,
    };
  }

  function openTab(tab) {
    rememberShown();
    state.tab = tab;
    hide(document.getElementById("check-view"), tab !== "check");
    hide(document.getElementById("history-view"), tab !== "history");
    hide(document.getElementById("settings-view"), tab !== "settings");
    ["check", "history", "settings"].forEach(function (name) {
      var button = document.getElementById("tab-" + name);
      if (name === tab) {
        button.classList.add("active");
        button.setAttribute("aria-current", "page");
      } else {
        button.classList.remove("active");
        button.removeAttribute("aria-current");
      }
    });
    clearResult();
    if (tab === "history") {
      state.keptView = remembered.history;
      loadAnalyses(remembered.history ? String(remembered.history.analysisId) : null);
    } else if (tab === "settings") {
      // The settings screen loads its own data each time it opens (settings.js).
      if (window.KtsSettings) window.KtsSettings.open();
    } else if (state.checkRunId !== null) {
      var back = remembered.check;
      state.keptView = back && String(back.analysisId) === String(state.checkRunId) ? back : null;
      showAnalysis(state.checkRunId);
    }
  }

  document.getElementById("tab-check").addEventListener("click", function () {
    openTab("check");
  });
  document.getElementById("tab-history").addEventListener("click", function () {
    openTab("history");
  });
  document.getElementById("tab-settings").addEventListener("click", function () {
    openTab("settings");
  });

  // The list is asked for each time the history opens; only the latest answer may fill it.
  var analysesAsked = 0;

  // wanted: the analysis to open again once the list is there (R125).
  function loadAnalyses(wanted) {
    analysesAsked += 1;
    var asked = analysesAsked;
    return getJson("/api/logistics-audit/analyses")
      .then(function (body) {
        if (asked !== analysesAsked || state.tab !== "history") return;
        select.textContent = "";
        var empty = document.getElementById("analysis-empty");
        if (!body.analyses.length) {
          empty.removeAttribute("hidden");
          return;
        }
        empty.setAttribute("hidden", "hidden");
        // Nothing is opened by itself: the person chooses (R108).
        select.appendChild(el("option", { text: t("ui.history.choose"), attrs: { value: "" } }));
        body.analyses.forEach(function (item) {
          var label = t("ui.analysis.option", {
            date: moment(item.performed_at),
            shipments: item.shipments,
            flagged: item.flagged,
          });
          select.appendChild(el("option", { text: label, attrs: { value: String(item.id) } }));
        });
        select.value = "";
        var known = body.analyses.some(function (item) {
          return String(item.id) === wanted;
        });
        if (known) {
          select.value = wanted;
          showAnalysis(wanted);
        } else {
          state.keptView = null;
          remembered.history = null;
        }
      })
      .catch(function (error) {
        if (asked === analysesAsked && state.tab === "history") showError(error);
      });
  }

  select.addEventListener("change", function () {
    if (select.value) showAnalysis(select.value);
    else {
      // The choice taken back: nothing to come back to (R126).
      remembered.history = null;
      clearResult();
    }
  });

  function loadAnalysis(id) {
    state.analysisId = id;
    state.summary = null;
    // The Excel report of the analysis on the screen: its three sheets are the tabs (R089).
    exportLink.setAttribute("href", "/api/logistics-audit/analyses/" + encodeURIComponent(id) + "/export");
    // Another analysis opens on its problems, without the search typed for the previous one;
    // after a change of language, as it was (R125).
    var kept = state.keptView;
    state.keptView = null;
    state.view = kept && VIEWS.indexOf(kept.view) !== -1 ? kept.view : "problems";
    state.q = kept && typeof kept.q === "string" ? kept.q : "";
    state.status = kept && typeof kept.status === "string" ? kept.status : "";
    state.charge = kept && typeof kept.charge === "string" ? kept.charge : "";
    searchInput.value = state.q;
    clearError();
    // Nothing of the previous analysis stays beside the one now chosen, not even while this one
    // loads or when it fails: the figures on the screen always belong to the selected analysis.
    var summaryBox = document.getElementById("summary");
    summaryBox.textContent = "";
    summaryBox.appendChild(el("p", { className: "muted", text: t("ui.common.loading") }));
    tabsBox.textContent = "";
    clearView();
    return getJson("/api/logistics-audit/analyses/" + encodeURIComponent(id))
      .then(function (summary) {
        // A slower answer for an analysis no longer chosen is dropped, and so is its failure.
        if (state.analysisId !== id) return;
        state.summary = summary;
        renderSummary(summary);
        renderTabs();
        renderView();
      })
      .catch(function (error) {
        if (state.analysisId !== id) return;
        summaryBox.textContent = "";
        showError(error);
      });
  }

  // --- summary: four figures (R110) ----------------------------------------------------------

  function tile(labelKey, value, className) {
    return el("div", { className: "col" }, [
      el("div", { className: "summary-tile h-100 " + (className || "") }, [
        el("div", { className: "summary-tile__label", text: t(labelKey) }),
        el("div", { className: "summary-tile__value", text: value }),
      ]),
    ]);
  }

  function renderSummary(summary) {
    var box = document.getElementById("summary");
    box.textContent = "";
    box.appendChild(
      el("div", { className: "row row-cols-2 row-cols-lg-4 g-2 mb-2" }, [
        tile("ui.summary.invoice_total", money(summary.invoice_total)),
        tile("ui.summary.shipments", String(summary.shipments)),
        tile("ui.summary.problems", String(summary.problems.shipments), summary.problems.shipments ? "summary-tile--alert" : ""),
        tile("ui.summary.overpaid", money(summary.problems.overpaid), "summary-tile--alert"),
      ])
    );
    // What DPD charged too little is shown too, smaller: neither side is hidden (owner, 25.09).
    box.appendChild(
      el("p", {
        className: "muted mb-0",
        text:
          t("ui.summary.underpaid", { amount: money(summary.problems.underpaid) }) +
          " · " +
          t("ui.summary.invoices") +
          ": " +
          summary.invoices
            .map(function (invoice) {
              return invoice.invoice_no + " — " + money(invoice.total);
            })
            .join("; "),
      })
    );
  }

  // --- tabs of the result and the search (R110, R109) ----------------------------------------

  var LIST_VIEWS = ["problems", "all"];
  var VIEWS = ["problems", "limit", "all", "unchecked", "products"];

  function renderTabs() {
    var summary = state.summary;
    // Every tab has its figure (R124): overweight charges questionable of those made.
    var limit = summary.tabs.limit;
    tabsBox.textContent = "";
    [
      ["problems", t("ui.tabs.problems", { count: summary.problems.shipments })],
      ["limit", limit.charged ? t("ui.tabs.limit", limit) : t("ui.tabs.limit_empty")],
      ["all", t("ui.tabs.all", { count: summary.shipments })],
      ["unchecked", t("ui.tabs.unchecked", { count: summary.tabs.unchecked })],
      ["products", t("ui.tabs.products", { count: summary.tabs.products })],
    ].forEach(function (pair) {
      var active = pair[0] === state.view;
      var button = el("button", {
        className: "nav-link" + (active ? " active" : ""),
        text: pair[1],
        attrs: { type: "button", "data-view": pair[0] },
      });
      if (active) button.setAttribute("aria-current", "true");
      button.addEventListener("click", function () {
        state.view = pair[0];
        renderTabs();
        renderView();
      });
      tabsBox.appendChild(button);
    });
  }

  // Every change of tab or search starts a new generation: a list asked for earlier is dropped.
  function clearView() {
    state.viewGeneration += 1;
    shipmentsBox.textContent = "";
    document.getElementById("groups").textContent = "";
  }

  function renderView() {
    clearView();
    var mine = state.viewGeneration;
    var summary = state.summary;
    if (LIST_VIEWS.indexOf(state.view) !== -1) {
      var view = state.view;
      var q = state.q;
      var box = shipmentsBox;
      var filters = { status: "", charge: "" };
      if (view === "all") {
        filters = { status: state.status, charge: state.charge };
        shipmentsBox.appendChild(renderFilters());
        box = el("div");
        shipmentsBox.appendChild(box);
      }
      var narrowed = q || filters.status || filters.charge;
      box.appendChild(
        shipmentGrid(
          function (analysisId, query) {
            return viewUrl(analysisId, view, q, query, filters);
          },
          function () {
            return mine === state.viewGeneration;
          },
          narrowed ? "ui.list.not_found" : view === "problems" ? "ui.list.no_problems" : "ui.list.empty"
        )
      );
    } else if (state.view === "limit") {
      loadLimit(function () {
        return mine === state.viewGeneration;
      });
    } else if (state.view === "products") {
      loadProducts(function () {
        return mine === state.viewGeneration;
      });
    } else {
      // One line per reason: what could not be checked, and why (R110).
      renderGroups(
        summary.groups.filter(function (group) {
          return group.kind === "unchecked";
        })
      );
    }
  }

  function viewUrl(analysisId, view, q, page, filters) {
    var query = [];
    if (view === "problems") query.push("view=problems");
    // A status and a charge hold for the same verdict, as the server reads them (4A-2).
    if (filters.status) query.push("status=" + encodeURIComponent(filters.status));
    if (filters.charge) query.push("charge=" + encodeURIComponent(filters.charge));
    if (q) query.push("q=" + encodeURIComponent(q));
    return "/api/logistics-audit/analyses/" + encodeURIComponent(analysisId) + "/shipments?" + query.concat(pageQuery(page)).join("&");
  }

  // The sorted column and the page the list asks the server for. The server always pages
  // (at most SERVER_PAGE rows); "all" (R120) is fetched as its pages, one after another.
  var SERVER_PAGE = 500;

  function pageQuery(page) {
    var query = [];
    if (page.sort) query.push("sort=" + page.sort, "order=" + page.order);
    if (page.size) query.push("page=" + page.page, "page_size=" + page.size);
    else query.push("page=" + (page.page || 1), "page_size=" + SERVER_PAGE);
    return query;
  }

  // The filters of "All shipments" (R119): the statuses this analysis has, findings first, and
  // the charges of its invoice lines, as named on the invoice.
  function renderFilters() {
    var summary = state.summary;
    var statuses = STATUS_ORDER.filter(function (status) {
      return summary.verdicts_by_status[status];
    });
    var charges = [];
    summary.groups.forEach(function (group) {
      if (group.charge !== null && charges.indexOf(group.charge) === -1) charges.push(group.charge);
    });
    charges.sort();
    return el("div", { className: "d-flex flex-wrap gap-2 mb-2 list-filters" }, [
      filterSelect(
        "filter-status",
        "status",
        "ui.filters.status",
        "ui.filters.any_status",
        statuses.map(function (status) {
          return [status, t("ui.status." + status)];
        })
      ),
      filterSelect(
        "filter-charge",
        "charge",
        "ui.filters.charge",
        "ui.filters.any_charge",
        charges.map(function (charge) {
          return [charge, charge];
        })
      ),
    ]);
  }

  function filterSelect(id, field, labelKey, anyKey, choices) {
    var options = [el("option", { text: t(anyKey), attrs: { value: "" } })].concat(
      choices.map(function (choice) {
        return el("option", { text: choice[1], attrs: { value: choice[0] } });
      })
    );
    var select = el("select", { className: "form-select form-select-sm w-auto", attrs: { id: id, "aria-label": t(labelKey) } }, options);
    select.value = state[field];
    select.addEventListener("change", function () {
      state[field] = select.value;
      renderView();
    });
    return select;
  }

  // A search looks within the open list; from any other tab it looks in all shipments.
  function search() {
    if (!state.summary) return;
    state.q = searchInput.value.trim();
    if (LIST_VIEWS.indexOf(state.view) === -1) state.view = "all";
    renderTabs();
    renderView();
  }

  searchInput.addEventListener("keydown", function (event) {
    if (event.key === "Enter") {
      event.preventDefault();
      search();
    }
  });
  searchButton.addEventListener("click", search);

  // --- the "By product" tab (R113) -----------------------------------------------------------

  // One product billed at different weights: our weight beside the spread of DPD's.
  function loadProducts(isCurrent) {
    var analysisId = state.analysisId;
    return getJson("/api/logistics-audit/analyses/" + encodeURIComponent(analysisId) + "/products")
      .then(function (body) {
        if (state.analysisId !== analysisId || !isCurrent()) return;
        renderProducts(body);
      })
      .catch(function (error) {
        if (state.analysisId === analysisId && isCurrent()) showError(error);
      });
  }

  // "14.00" when all agree, "14.00–14.40" when our weight differs between shipments.
  function range(low, high) {
    if (low === null || high === null) return EMPTY;
    return low === high ? low : low + "–" + high;
  }

  function renderProducts(body) {
    shipmentsBox.textContent = "";
    shipmentsBox.appendChild(
      el("p", { className: "muted mb-1", text: t(body.products.length ? "ui.products.rule" : "ui.products.none") })
    );
    // Said even when no product is linked at all: that is when the count matters most.
    if (body.without_product) {
      shipmentsBox.appendChild(
        el("p", { className: "muted", text: t("ui.products.without", { count: body.without_product }) })
      );
    }
    if (!body.products.length) return;
    shipmentsBox.appendChild(
      grid({
        className: "table-hover products-table",
        items: body.products,
        columns: [
          { label: t("ui.products.col_article"), sort: "article", value: function (item) { return item.article; } },
          { label: t("ui.products.col_shipments"), sort: "shipments", value: function (item) { return item.shipments; } },
          { label: t("ui.products.col_ours"), sort: "ours", value: function (item) { return number(item.ours_min); } },
          { label: t("ui.products.col_dpd_min"), sort: "dpd_min", value: function (item) { return number(item.dpd_min); } },
          { label: t("ui.products.col_dpd_avg"), sort: "dpd_avg", value: function (item) { return number(item.dpd_avg); } },
          { label: t("ui.products.col_dpd_max"), sort: "dpd_max", value: function (item) { return number(item.dpd_max); } },
          { label: t("ui.products.col_discrepancies"), sort: "discrepancies", value: function (item) { return item.discrepancies; } },
          { label: t("ui.products.col_limits"), sort: "limits", value: function (item) { return item.limit_charged; } },
        ],
        rows: productRows,
      })
    );
  }

  function productRows(item, index) {
    var row = el(
      "tr",
      {
        className: "product-row",
        attrs: { "data-product-index": String(index), role: "button", tabindex: "0", "aria-expanded": "false" },
      },
      [
        el("td", { className: "fw-semibold", text: item.article }),
        el("td", { text: String(item.shipments) }),
        el("td", { text: range(item.ours_min, item.ours_max) }),
        el("td", { text: orEmpty(item.dpd_min) }),
        el("td", { text: orEmpty(item.dpd_avg) }),
        el("td", { text: orEmpty(item.dpd_max) }),
        el("td", { text: String(item.discrepancies) }),
        el("td", { text: t("ui.products.limits", { charged: item.limit_charged, doubtful: item.limit_doubtful }) }),
      ]
    );
    var cell = el("td", { attrs: { colspan: "8" } }, [productShipments(item.shipments_list)]);
    var detail = el("tr", { className: "product-detail", attrs: { hidden: "hidden" } }, [cell]);
    function toggle() {
      var open = detail.hasAttribute("hidden");
      if (open) detail.removeAttribute("hidden");
      else detail.setAttribute("hidden", "hidden");
      row.setAttribute("aria-expanded", open ? "true" : "false");
    }
    row.addEventListener("click", toggle);
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggle();
      }
    });
    return [row, detail];
  }

  // A product's shipments side by side, sorted within the product; a weight DPD billed out of
  // line and a doubtful charge in red; a row opens the shipment's card.
  function productShipments(items) {
    return grid({
      className: "table-hover mb-0",
      items: items,
      columns: [
        { label: t("ui.limit.col_consignment"), sort: "consignment", value: function (item) { return item.consignment_no; } },
        { label: t("ui.products.col_kind"), sort: "kind", value: function (item) { return t("ui.kind." + item.service_kind); } },
        { label: t("ui.products.col_country"), sort: "country", value: function (item) { return item.destination_country; } },
        { label: t("ui.products.col_ours"), sort: "ours", value: function (item) { return number(item.expected); } },
        { label: t("ui.limit.col_dpd"), sort: "dpd", value: function (item) { return number(item.dpd_weight); } },
        { label: t("ui.limit.col_charged"), sort: "charged", value: function (item) { return number(item.limit_charged); } },
        { label: t("ui.limit.col_conclusion"), sort: "conclusion", value: conclusionRank },
      ],
      rows: function (item) {
        var doubtful = item.limit_conclusion === "doubtful" || item.limit_conclusion === "unfounded";
        var row = el(
          "tr",
          { className: "shipment-row", attrs: { "data-shipment-id": String(item.shipment_id), role: "button", tabindex: "0" } },
          [
            el("td", { text: item.consignment_no }),
            el("td", { text: t("ui.kind." + item.service_kind) }),
            el("td", { text: orEmpty(item.destination_country) }),
            el("td", { text: orEmpty(item.expected) }),
            el("td", { className: item.discrepancy ? "text-danger fw-semibold" : "", text: orEmpty(item.dpd_weight) }),
            el("td", { text: orEmpty(item.limit_charged) }),
            el("td", {
              className: doubtful ? "text-danger fw-semibold" : "",
              text: item.limit_conclusion ? t("ui.limit.conclusion." + item.limit_conclusion) : EMPTY,
            }),
          ]
        );
        opensCard(row, item.shipment_id);
        return row;
      },
    });
  }

  function conclusionRank(item) {
    var conclusion = item.limit_conclusion !== undefined ? item.limit_conclusion : item.conclusion;
    return conclusion ? CONCLUSION_ORDER.indexOf(conclusion) : null;
  }

  function opensCard(row, shipmentId) {
    function open() {
      openCard(shipmentId);
    }
    row.addEventListener("click", open);
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
  }

  // --- the technical limit tab (R112) --------------------------------------------------------

  // Is each charge for exceeding the technical limit well founded by the customer's own weight?
  function loadLimit(isCurrent) {
    var analysisId = state.analysisId;
    return getJson("/api/logistics-audit/analyses/" + encodeURIComponent(analysisId) + "/technical-limit")
      .then(function (body) {
        if (state.analysisId !== analysisId || !isCurrent()) return;
        renderLimit(body);
      })
      .catch(function (error) {
        if (state.analysisId === analysisId && isCurrent()) showError(error);
      });
  }

  function renderLimit(body) {
    shipmentsBox.textContent = "";
    var summary = body.summary;
    if (!summary.charged) {
      shipmentsBox.appendChild(el("p", { className: "muted", text: t("ui.limit.none") }));
      return;
    }
    shipmentsBox.appendChild(
      el("p", { className: "mb-1", text: t("ui.limit.summary", { charged: summary.charged, amount: summary.charged_amount }) })
    );
    if (summary.unfounded) {
      shipmentsBox.appendChild(
        el("p", {
          className: "mb-1 fw-semibold text-danger",
          text: t("ui.limit.unfounded", { count: summary.unfounded, amount: summary.unfounded_amount }),
        })
      );
    }
    shipmentsBox.appendChild(
      el("p", {
        className: "mb-1 fw-semibold" + (summary.doubtful ? " text-danger" : ""),
        text: t("ui.limit.doubtful", { count: summary.doubtful, amount: summary.doubtful_amount }),
      })
    );
    if (summary.no_data) {
      shipmentsBox.appendChild(el("p", { className: "mb-1 muted", text: t("ui.limit.no_data", { count: summary.no_data }) }));
    }
    var limit = body.rows.length && body.rows[0].limit ? body.rows[0].limit : EMPTY;
    shipmentsBox.appendChild(el("p", { className: "muted", text: t("ui.limit.rule", { limit: limit }) }));
    shipmentsBox.appendChild(
      grid({
        className: "table-hover limit-table",
        items: body.rows,
        columns: [
          { label: t("ui.limit.col_consignment"), sort: "consignment", value: function (item) { return item.consignment_no; } },
          { label: t("ui.limit.col_article"), sort: "article", value: function (item) { return item.article; } },
          { label: t("ui.limit.col_box") },
          { label: t("ui.limit.col_gross"), sort: "gross", value: function (item) { return number(item.gross); } },
          { label: t("ui.limit.col_volumetric"), sort: "volumetric", value: function (item) { return number(item.volumetric); } },
          { label: t("ui.limit.col_ours"), sort: "ours", value: function (item) { return number(item.expected); } },
          { label: t("ui.limit.col_dpd"), sort: "dpd", value: function (item) { return number(item.dpd_weight); } },
          { label: t("ui.limit.col_charged"), sort: "charged", value: function (item) { return number(item.charged); } },
          { label: t("ui.limit.col_conclusion"), sort: "conclusion", value: conclusionRank },
        ],
        rows: limitRow,
      })
    );
  }

  function limitRow(item) {
    var volumetric = orEmpty(item.volumetric);
    if (item.volumetric !== null && item.divisor !== null) volumetric += " (÷" + item.divisor + ")";
    var doubtful = item.conclusion === "doubtful" || item.conclusion === "unfounded";
    var row = el(
      "tr",
      {
        className: "shipment-row" + (doubtful ? " limit-row--doubtful" : ""),
        attrs: { "data-shipment-id": String(item.shipment_id), role: "button", tabindex: "0" },
      },
      [
        el("td", { text: item.consignment_no }),
        el("td", { text: orEmpty(item.article) }),
        el("td", { text: item.dimensions ? item.dimensions.join(" × ") : EMPTY }),
        el("td", { text: orEmpty(item.gross) }),
        el("td", { text: volumetric }),
        el("td", { className: "fw-semibold", text: orEmpty(item.expected) }),
        el("td", { text: orEmpty(item.dpd_weight) }),
        el("td", { text: item.charged }),
        el("td", { className: doubtful ? "text-danger fw-semibold" : "", text: t("ui.limit.conclusion." + item.conclusion) }),
      ]
    );
    function open() {
      openCard(item.shipment_id);
    }
    row.addEventListener("click", open);
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    return row;
  }

  // --- groups and their shipments (R087) -----------------------------------------------------

  function renderGroups(groups) {
    var box = document.getElementById("groups");
    box.textContent = "";
    if (!groups.length) {
      box.appendChild(el("p", { className: "muted", text: t("ui.groups.empty") }));
      return;
    }
    var ordered = groups.slice().sort(function (a, b) {
      return statusRank(a.status) - statusRank(b.status);
    });
    box.appendChild(
      grid({
        className: "table-hover groups-table",
        items: ordered,
        columns: [
          { label: t("ui.groups.status"), sort: "status", value: function (group) { return statusRank(group.status); } },
          { label: t("ui.groups.rule"), sort: "rule", value: function (group) { return t("ui.rule." + group.rule); } },
          { label: t("ui.groups.charge"), sort: "charge", value: function (group) { return group.charge; } },
          { label: t("ui.groups.verdicts"), sort: "verdicts", value: function (group) { return group.verdicts; } },
          { label: t("ui.groups.shipments"), sort: "shipments", value: function (group) { return group.shipments; } },
        ],
        rows: groupRows,
      })
    );
  }

  function groupRows(group, index) {
    var row = el(
      "tr",
      {
        className: "group-row",
        attrs: { "data-group-index": String(index), role: "button", tabindex: "0", "aria-expanded": "false" },
      },
      [
        el("td", {}, [badge(group.status)]),
        el("td", {}, [ruleName(group.rule)]),
        group.charge === null ? el("td", { text: t("ui.groups.whole_shipment") }) : el("td", {}, [chargeName(group.charge)]),
        el("td", { text: String(group.verdicts) }),
        el("td", { text: String(group.shipments) }),
      ]
    );
    var cell = el("td", { attrs: { colspan: "5" } });
    var detail = el("tr", { className: "group-detail", attrs: { hidden: "hidden" } }, [cell]);
    // Every opening and closing starts a new generation; an answer to an older one is dropped,
    // so a group closed and opened again before its answer shows its shipments once.
    var generation = 0;
    function toggle() {
      generation += 1;
      if (detail.hasAttribute("hidden")) {
        var mine = generation;
        detail.removeAttribute("hidden");
        row.setAttribute("aria-expanded", "true");
        cell.textContent = "";
        cell.appendChild(
          shipmentGrid(
            function (analysisId, page) {
              return groupUrl(analysisId, group, page);
            },
            function () {
              return mine === generation;
            },
            "ui.list.empty"
          )
        );
      } else {
        detail.setAttribute("hidden", "hidden");
        row.setAttribute("aria-expanded", "false");
      }
    }
    row.addEventListener("click", toggle);
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        toggle();
      }
    });
    return [row, detail];
  }

  // The group's own filter, as the summary named it: a charge only when the group has one.
  function groupUrl(analysisId, group, page) {
    var query = ["status=" + encodeURIComponent(group.status), "rule=" + encodeURIComponent(group.rule)];
    if (group.charge !== null) query.push("charge=" + encodeURIComponent(group.charge));
    return "/api/logistics-audit/analyses/" + encodeURIComponent(analysisId) + "/shipments?" + query.concat(pageQuery(page)).join("&");
  }

  // A list of shipments the server pages and sorts (R120, R122). urlFor(analysisId, page): the
  // list's address; isCurrent: whether the list is still wanted as it was when asked for;
  // emptyKey: what an empty list says.
  function shipmentGrid(urlFor, isCurrent, emptyKey) {
    var analysisId = state.analysisId;
    function stillWanted() {
      return state.analysisId === analysisId && isCurrent();
    }
    return grid({
      className: "table-hover mb-2",
      emptyKey: emptyKey,
      columns: [
        { label: t("ui.list.consignment"), sort: "consignment" },
        { label: t("ui.list.reference"), sort: "reference" },
        { label: t("ui.list.date"), sort: "date" },
        { label: t("ui.list.kind"), sort: "kind" },
        { label: t("ui.list.country"), sort: "country" },
        { label: t("ui.list.weight"), sort: "weight" },
        { label: t("ui.list.total"), sort: "total" },
        { label: t("ui.list.at_stake"), sort: "at_stake" },
        { label: t("ui.list.statuses") },
      ],
      rows: shipmentRow,
      load: function (page, done, isCurrent) {
        var collected = [];
        function wanted() {
          return stillWanted() && isCurrent();
        }
        // One page, or every page of the whole list when "all" rows are shown (R120). A load made
        // stale by another choice stops: no further page, no error shown over the new result.
        function fetchPage(number) {
          var asked = page.size ? page : { page: number, size: 0, sort: page.sort, order: page.order };
          return getJson(urlFor(analysisId, asked)).then(function (body) {
            if (!wanted()) return;
            collected = collected.concat(body.shipments);
            var more = !page.size && body.shipments.length === SERVER_PAGE && collected.length < body.total;
            if (more) return fetchPage(number + 1);
            done(collected, body.total);
          });
        }
        fetchPage(1).catch(function (error) {
          if (wanted()) showError(error);
        });
      },
    });
  }

  function shipmentRow(item) {
    var row = el(
      "tr",
      { className: "shipment-row", attrs: { "data-shipment-id": String(item.id), role: "button", tabindex: "0" } },
      [
        el("td", { text: item.consignment_no }),
        el("td", { text: orEmpty(item.customer_ref) }),
        el("td", { text: day(item.sending_date) }),
        el("td", { text: t("ui.kind." + item.service_kind) }),
        el("td", { text: orEmpty(item.destination_country) }),
        el("td", { text: orEmpty(item.dpd_weight) }),
        el("td", { text: orEmpty(item.total_price) }),
        el("td", { className: "fw-semibold", text: orEmpty(item.at_stake) }),
        el("td", {}, [
          el(
            "div",
            { className: "d-flex flex-wrap gap-1 justify-content-center" },
            item.statuses
              .slice()
              .sort(function (a, b) {
                return statusRank(a) - statusRank(b);
              })
              .map(badge)
          ),
        ]),
      ]
    );
    function open() {
      openCard(item.id);
    }
    row.addEventListener("click", open);
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    return row;
  }

  // --- shipment card (R007) ------------------------------------------------------------------

  function openCard(shipmentId) {
    var analysisId = state.analysisId;
    // Only the shipment opened last may fill the card: an earlier, slower answer is dropped.
    state.cardRequest += 1;
    var request = state.cardRequest;
    var url = "/api/logistics-audit/analyses/" + encodeURIComponent(analysisId) + "/shipments/" + encodeURIComponent(shipmentId);
    return getJson(url)
      .then(function (card) {
        if (state.analysisId !== analysisId || state.cardRequest !== request) return;
        renderCard(card);
        var modal = document.getElementById("shipment-card");
        window.bootstrap.Modal.getOrCreateInstance(modal).show();
      })
      .catch(function (error) {
        if (state.analysisId === analysisId && state.cardRequest === request) showError(error);
      });
  }

  function facts(pairs) {
    var list = el("dl", { className: "row mb-0 card-facts" });
    pairs.forEach(function (pair) {
      list.appendChild(el("dt", { className: "col-sm-5", text: t(pair[0]) }));
      list.appendChild(el("dd", { className: "col-sm-7", text: orEmpty(pair[1]) }));
    });
    return list;
  }

  function section(titleKey, children) {
    return el("section", { className: "mb-4" }, [el("h3", { className: "h6", text: t(titleKey) })].concat(children));
  }

  function measures(weight, length, width, height) {
    return orEmpty(weight) + " / " + [length, width, height].map(orEmpty).join(" × ");
  }

  function renderCard(card) {
    var shipment = card.shipment;
    document.getElementById("shipment-card-title").textContent = t("ui.card.title", {
      consignment: shipment.consignment_no,
    });
    var body = document.getElementById("shipment-card-body");
    body.textContent = "";

    body.appendChild(
      el("div", { className: "row" }, [
        el("div", { className: "col-lg-6" }, [
          facts([
            ["ui.card.invoice", shipment.invoice_no],
            ["ui.card.consignment", shipment.consignment_no],
            ["ui.card.service_date", day(shipment.service_date)],
            ["ui.card.sending_date", day(shipment.sending_date)],
            ["ui.card.kind", t("ui.kind." + shipment.service_kind)],
            ["ui.card.destination", shipment.destination_country],
          ]),
        ]),
        el("div", { className: "col-lg-6" }, [
          facts([
            ["ui.card.weight", shipment.dpd_weight],
            ["ui.card.parcels", shipment.parcel_count],
            ["ui.card.total", shipment.total_price],
            ["ui.card.reference", shipment.customer_ref],
            ["ui.card.sku", shipment.sku],
            ["ui.card.content", shipment.content],
          ]),
        ]),
      ])
    );

    // How our weight was reckoned, from the box to the conclusion; what is wrong in red (R114, R118).
    if (card.weight_steps) {
      body.appendChild(
        section("ui.card.steps", [
          el(
            "ol",
            { className: "weight-steps mb-0" },
            card.weight_steps.map(function (step) {
              return el("li", {
                className: step.problem ? "text-danger fw-semibold" : "",
                text: t("ui.steps." + step.key, step.params),
              });
            })
          ),
        ])
      );
    }

    body.appendChild(
      section("ui.card.lines", [
        table(
          [t("ui.card.line_charge"), t("ui.card.line_parcel"), t("ui.card.line_amount")],
          card.charge_lines.map(function (line) {
            var marks = [line.is_header ? "fw-semibold" : "", line.problem ? "text-danger" : ""];
            return el("tr", { className: marks.join(" ").trim() }, [
              el("td", {}, [chargeName(line.charge_type)]),
              el("td", { text: orEmpty(line.parcel) }),
              el("td", { text: line.amount }),
            ]);
          })
        ),
      ])
    );

    body.appendChild(
      section(
        "ui.card.verdicts",
        card.verdicts.map(function (verdict) {
          var heading = [badge(verdict.status), el("strong", { className: "ms-1" }, [ruleName(verdict.rule)])];
          if (verdict.charge !== null) {
            heading.push(el("span", { className: "muted", text: " · " }), chargeName(verdict.charge));
          }
          var figures = [];
          [
            ["ui.card.expected", verdict.expected],
            ["ui.card.actual", verdict.actual],
            ["ui.card.difference", verdict.difference],
          ].forEach(function (pair) {
            if (pair[1] !== null) figures.push(t(pair[0]) + ": " + pair[1] + " " + verdict.unit);
          });
          if (verdict.tariff_version) figures.push(t("ui.card.version") + ": " + verdict.tariff_version);
          return el("div", { className: "verdict mb-3" + (verdict.problem ? " verdict--problem" : "") }, [
            el("div", { className: "verdict__heading" }, heading),
            el("p", { className: "mb-1" + (verdict.problem ? " text-danger" : ""), text: verdict.text }),
            figures.length
              ? el("p", { className: "mb-0 " + (verdict.problem ? "text-danger fw-semibold" : "muted"), text: figures.join("; ") })
              : null,
          ]);
        })
      )
    );

    var order = card.order;
    var product = card.product;
    body.appendChild(
      el("div", { className: "row" }, [
        el("div", { className: "col-lg-6" }, [
          section("ui.card.order", [
            order
              ? facts([
                  ["ui.card.order_file", order.file + " (" + day(order.file_date) + ")"],
                  ["ui.card.reference", order.customer_ref],
                  ["ui.card.sku", order.sku],
                  ["ui.card.destination", order.destination_country],
                  ["ui.card.postal", order.postal_code],
                  ["ui.card.parcel", measures(order.parcel_weight, order.length_cm, order.width_cm, order.height_cm)],
                  [
                    "ui.card.guarantee",
                    order.dpd_guarantee === null ? null : t(order.dpd_guarantee ? "ui.common.yes" : "ui.common.no"),
                  ],
                ])
              : el("p", { className: "muted", text: t("ui.card.order_none") }),
          ]),
        ]),
        el("div", { className: "col-lg-6" }, [
          section("ui.card.product", [
            product
              ? facts([
                  ["ui.card.sku", product.article_number],
                  ["ui.card.gross", product.gross_weight],
                  ["ui.card.dimensions", [product.length_cm, product.width_cm, product.height_cm].map(orEmpty).join(" × ")],
                ])
              : el("p", { className: "muted", text: t("ui.card.product_none") }),
            product && product.implausible_dimensions
              ? el("p", { className: "text-danger mb-0", text: t("ui.card.implausible") })
              : null,
          ]),
        ]),
      ])
    );
  }

  // --- kept over a change of language (R125) ---------------------------------------------------

  // The language switch reloads the page (app.js); what was open is kept for that one reload, in
  // this tab of the browser. Any other opening starts empty (R108).
  var KEEP_KEY = "kts.keep.screen";

  function keepForLanguage() {
    rememberShown();
    var kept = {
      tab: state.tab,
      checkRunId: state.checkRunId,
      check: remembered.check,
      history: remembered.history,
    };
    try {
      window.sessionStorage.setItem(KEEP_KEY, JSON.stringify(kept));
    } catch (error) {
      // Not kept: the page opens empty in the other language.
    }
  }

  function takeKept() {
    try {
      var saved = window.sessionStorage.getItem(KEEP_KEY);
      window.sessionStorage.removeItem(KEEP_KEY);
      var kept = saved ? JSON.parse(saved) : null;
      return kept && ["check", "history", "settings"].indexOf(kept.tab) !== -1 ? kept : null;
    } catch (error) {
      return null;
    }
  }

  // A remembered view as read back: something else is nothing to open.
  function readView(item) {
    return item && typeof item === "object" && item.analysisId !== null && item.analysisId !== undefined ? item : null;
  }

  function restore(kept) {
    state.checkRunId = kept.checkRunId === null || kept.checkRunId === undefined ? null : kept.checkRunId;
    remembered.check = readView(kept.check);
    remembered.history = readView(kept.history);
    openTab(kept.tab);
  }

  // After every script of the page: the settings screen is the last one.
  function whenReady(action) {
    if (document.readyState === "loading" && document.addEventListener) {
      document.addEventListener("DOMContentLoaded", action);
    } else action();
  }

  window.KtsKeepers = window.KtsKeepers || [];
  window.KtsKeepers.push(keepForLanguage);
  var keptScreen = takeKept();
  if (keptScreen) {
    whenReady(function () {
      restore(keptScreen);
    });
  } else if (window.location.hash === "#settings") {
    // The platform settings screen links here (D-63).
    whenReady(function () {
      openTab("settings");
    });
  }

  // The check shows the analysis it has just saved; it waits if the history is open.
  window.KtsScreen = {
    showCheck: function (id) {
      state.checkRunId = id;
      // A new check opens on its problems.
      remembered.check = null;
      state.keptView = null;
      if (state.tab === "check") showAnalysis(id);
    },
  };
})();
