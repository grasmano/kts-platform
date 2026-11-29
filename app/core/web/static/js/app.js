// The shell script: header indicator, language and theme (ported from kts-logistics-auditor).
// It holds no text for people: every text comes from the catalogue through the body's
// data-ui-text attribute (SECURITY_BASELINE §7: data for scripts via data-*, no inline <script>).
(function () {
  "use strict";

  var HEALTH_URL = "/readyz";
  var HEALTH_EVERY_MS = 15000;
  // A backend that accepted the request and hangs counts as unreachable, well before the next
  // check is due.
  var HEALTH_TIMEOUT_MS = 10000;
  var LANGUAGE_COOKIE = "lang";
  var YEAR_SECONDS = 365 * 24 * 60 * 60;

  var text = JSON.parse(document.body.getAttribute("data-ui-text"));

  // --- backend indicator ---------------------------------------------------------------------

  var status = document.getElementById("backend-status");

  function showStatus(state, label) {
    status.setAttribute("data-state", state);
    status.querySelector(".backend-status__text").textContent = label;
  }

  function checkHealth() {
    var controller = new AbortController();
    var timer = window.setTimeout(function () {
      controller.abort();
    }, HEALTH_TIMEOUT_MS);
    fetch(HEALTH_URL, { cache: "no-store", signal: controller.signal })
      .then(function (response) {
        if (response.ok) {
          showStatus("ok", text["ui.backend.ok"]);
        } else {
          showStatus("down", text["ui.backend.down"]);
        }
      })
      .catch(function () {
        showStatus("unreachable", text["ui.backend.unreachable"]);
      })
      .finally(function () {
        window.clearTimeout(timer);
      });
  }

  checkHealth();
  window.setInterval(checkHealth, HEALTH_EVERY_MS);

  // --- language ------------------------------------------------------------------------------

  document.querySelectorAll("[data-lang]").forEach(function (button) {
    button.addEventListener("click", function () {
      var language = button.getAttribute("data-lang");
      document.cookie =
        LANGUAGE_COOKIE + "=" + language + "; path=/; max-age=" + YEAR_SECONDS + "; SameSite=Lax";
      // The page comes back in the other language; a module keeps what its screen shows for that
      // one reload by registering a keeper (window.KtsKeepers, R125 of Logistics Audit). A keeper
      // that fails does not stop the switch.
      (window.KtsKeepers || []).forEach(function (keep) {
        try {
          keep();
        } catch (error) {
          // The language still changes; that screen starts empty.
        }
      });
      window.location.reload();
    });
  });

  // --- theme ---------------------------------------------------------------------------------

  var toggle = document.getElementById("theme-toggle");
  var root = document.documentElement;

  function currentTheme() {
    return root.getAttribute("data-bs-theme") === "dark" ? "dark" : "light";
  }

  // The button shows the icon of the theme it switches to, a sun or a moon; its words are the
  // label a screen reader reads and the tip a mouse shows.
  var SUN = "☀";
  var MOON = "☾";

  function labelToggle() {
    var toDark = currentTheme() !== "dark";
    var words = toDark ? text["ui.theme.dark"] : text["ui.theme.light"];
    toggle.textContent = toDark ? MOON : SUN;
    toggle.setAttribute("aria-label", words);
    toggle.setAttribute("title", words);
  }

  toggle.addEventListener("click", function () {
    var next = currentTheme() === "dark" ? "light" : "dark";
    root.setAttribute("data-theme", next);
    root.setAttribute("data-bs-theme", next);
    try {
      window.localStorage.setItem("theme", next);
    } catch (error) {
      // Storage may be blocked; the choice then lasts until the page is reloaded.
    }
    labelToggle();
  });

  labelToggle();
})();
