// Older workers can mix old HTML with new scripts. Bypass their "/" cache
// once, keeping the shortcut for the new page's activation guard.
const action = new URLSearchParams(location.search).get("painting");
const query = ["start", "stop"].includes(action) ? "?painting=" + action : "";
location.replace("/static/index.html" + query + location.hash);
