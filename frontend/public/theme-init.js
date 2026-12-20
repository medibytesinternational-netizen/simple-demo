// Apply the saved or system theme before first paint so there is no flash. Mirrors src/theme.ts.
// A separate file, not inline, so the page's content security policy can forbid inline scripts.
(function () {
  var theme = null;
  try { theme = localStorage.getItem("mb-theme"); } catch (e) {}
  if (theme !== "light" && theme !== "dark") theme = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
})();
