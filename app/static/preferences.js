// Run before CSS so a pinned theme is already active at first paint.
const root = document.documentElement;
const systemDark = matchMedia("(prefers-color-scheme: dark)");
function preference(name) {
  return document.cookie.split("; ").find((part) => part.startsWith(name + "="))?.split("=")[1];
}
function language() {
  const languages = [preference("readframe_lang"), ...navigator.languages];
  return languages.map((v) => v?.split("-")[0]).find((v) => ["de", "en"].includes(v)) || "de";
}
function applyTheme() {
  root.dataset.theme = preference("readframe_theme") || "system";
  const dark = root.dataset.theme === "dark" || (root.dataset.theme === "system" && systemDark.matches);
  document.querySelector('meta[name="theme-color"]').content = dark ? "#191a18" : "#f0f0ed";
}
root.lang = language();
applyTheme();
systemDark.addEventListener("change", applyTheme);
