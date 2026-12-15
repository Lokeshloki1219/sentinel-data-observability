// Sets the theme before the first paint. A file, not inline: the CSP allows same-origin scripts only.
// Same key as THEME_KEY in src/shell/Shell.tsx.
(function () {
  var theme = null;
  try {
    theme = localStorage.getItem("sentinel-theme");
  } catch (e) {
    // storage blocked: follow the system setting
  }
  if (theme !== "light" && theme !== "dark") {
    theme = matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  }
  document.documentElement.setAttribute("data-theme", theme);
})();
