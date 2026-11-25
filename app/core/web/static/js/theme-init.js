// Applied in <head> before the body is drawn, so a dark choice never flashes light first.
// A separate file, not an inline script: the CSP allows scripts from 'self' only.
(function () {
  "use strict";
  var theme = "light";
  try {
    theme = window.localStorage.getItem("theme") === "dark" ? "dark" : "light";
  } catch (error) {
    // Storage may be blocked; the light theme is the default.
  }
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.setAttribute("data-bs-theme", theme);
})();
