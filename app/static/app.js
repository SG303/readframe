"use strict";

const STYLES = [
  ["museum_oil", "Museum oil"],
  ["impressionism", "Impressionism"],
  ["cinema_65mm", "65mm cinema"],
  ["bw_fine_art", "Black and white"],
  ["watercolor", "Watercolour"],
  ["ink_wash", "Ink wash"],
  ["auto", "Let ReadFrame choose the style"],
];
const TOKEN_KEY = "readframe-token";
const PAGES = ["pictures", "books", "settings"];

const $ = (id) => document.getElementById(id);
let favourites = false;
let pendingPaint = false;
let savingBook = false;
const locale = () => root.lang + "-CH";
function t(key, ...values) {
  const pattern = root.lang === "de" && Object.hasOwn(german, key) ? german[key] : key;
  return pattern.replace(/\{(\d+)\}/g, (_, i) => values[i]);
}

// Capture only the original static labels, before inserting any book or user data.
const labels = [];
const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
while (walker.nextNode()) {
  const node = walker.currentNode;
  if (node.data.trim()) labels.push([node, "data", node.data.trim()]);
}
for (const el of document.querySelectorAll("[aria-label], [placeholder]")) {
  for (const attr of ["aria-label", "placeholder"]) {
    if (el.hasAttribute(attr)) labels.push([el.getAttributeNode(attr), "value", el.getAttribute(attr)]);
  }
}

function translate() {
  root.lang = language();
  for (const [node, prop, key] of labels) node[prop] = t(key);
  for (const select of document.querySelectorAll(".language")) select.value = preference("readframe_lang") || "";
  for (const key of Object.keys(renderKeys)) delete renderKeys[key];
  if ($("accessSheet").open) accessFields(accessMode);
  renderAccount();
  render();
}

$("theme").value = root.dataset.theme;
$("theme").onchange = () => {
  document.cookie = "readframe_theme=" + $("theme").value + "; Path=/; SameSite=Lax; Max-Age=34560000";
  applyTheme();
};
for (const select of document.querySelectorAll(".language")) {
  select.onchange = () => {
    document.cookie = "readframe_lang=" + select.value + "; Path=/; SameSite=Lax; Max-Age=34560000";
    translate();
  };
}

let state = null;
let viewId = null; // Picture browsed to in the player; null follows the displayed one.
let filter = ""; // Empty means all books.
let paintBookId = null;
let deleteArmed = false;
let offline = false;
let requestSeq = 0;
let toastTimer = null;
let pollTimer = null;
const renderKeys = {};

/* ---------- Helpers ---------- */

function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

const pct = (value) => Number(value || 0).toLocaleString(locale(), { style: "percent", maximumFractionDigits: 0 });
const fileUrl = (image, size) => `/api/images/${encodeURIComponent(image.id)}/file?size=${size}&private=1`;
const styleName = (value) =>
  value === "auto" ? t("Automatic style") : t(STYLES.find(([key]) => key === value)?.[1] || value);

function when(iso) {
  return new Date(iso).toLocaleString(locale(), {
    day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
  });
}

function ago(iso) {
  const minutes = Math.round((Date.now() - new Date(iso)) / 60000);
  const relative = new Intl.RelativeTimeFormat(locale(), { numeric: "auto" });
  if (minutes < 1) return t("just now");
  if (minutes < 60) return relative.format(-minutes, "minute");
  if (minutes < 1440) return relative.format(-Math.round(minutes / 60), "hour");
  return when(iso);
}

function serverMessage(message) {
  if (!message) return "";
  if (root.lang === "en" || Object.hasOwn(german, message)) return t(message);
  if (message.startsWith("Daily generation limit")) return t("Daily limit reached");
  if (message.startsWith("Gemini")) return t("Gemini request failed. Check the server log.");
  if (message.startsWith("Readwise")) return t("Readwise sync failed. See the server log for details.");
  if (message.startsWith("Book not found:")) return t("Book not found");
  if (message.startsWith("Image not found:")) return t("Image not found");
  return t("Request failed. Check the server log.");
}

function errorText(error) {
  return error instanceof TypeError ? t("Can’t reach ReadFrame") : serverMessage(error.message);
}

function toast(message) {
  if ($("locked").open) return;
  // Reopening the popover lifts it above any sheet that opened since.
  $("toast").hidePopover();
  $("toast").textContent = message;
  $("toast").showPopover();
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").hidePopover(), 3600);
}

// Polling must not rebuild lists the user is scrolling or focusing, so only redraw on change.
function changed(name, ...inputs) {
  const key = JSON.stringify(inputs);
  if (renderKeys[name] === key) return false;
  renderKeys[name] = key;
  return true;
}

/* ---------- Server ---------- */

function storedToken() {
  try { return localStorage.getItem(TOKEN_KEY) || ""; } catch { return ""; }
}

async function api(path, method = "GET", body, retry = true) {
  const headers = {};
  const token = storedToken();
  if (token) headers["X-API-Token"] = token;
  if (body) headers["Content-Type"] = "application/json";
  const res = await fetch(path, {
    method, headers, cache: "no-store", body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  // Only this explicit rejection precedes the handler. Never replay a timeout,
  // an upstream error or a request whose outcome is unknown.
  if (res.status === 401 && res.headers.get("X-ReadFrame-Access") === "required") {
    if (state) lock();
    if (retry && (!state || method !== "GET") && await unlock()) {
      return api(path, method, body, false);
    }
    throw new Error("Access token needed");
  }
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Server error ${res.status}`);
  return data;
}

function apply(next) {
  requestSeq += 1; // Outdates any poll still in flight.
  state = next;
  offline = false;
  render();
}

async function refresh() {
  if ($("locked").open) return;
  const seq = ++requestSeq;
  try {
    const next = await api("/api/state");
    if (seq !== requestSeq) return;
    state = next;
    offline = false;
  } catch (error) {
    if (seq !== requestSeq) return;
    offline = error instanceof TypeError;
    if (!offline && error.message !== "Access token needed") toast(errorText(error));
  }
  render();
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (document.hidden || $("locked").open) return;
  const delay = state?.status.generating_book_id ? 3000 : 10000;
  pollTimer = setTimeout(async () => {
    await refresh();
    schedulePoll();
  }, delay);
}

// Runs one change, shows the result, and reports failures in the server's own words.
async function act(button, work) {
  if (button) button.disabled = true;
  try {
    await work();
  } catch (error) {
    toast(errorText(error));
    await refresh();
  } finally {
    if (button) button.disabled = false;
    render();
  }
}

/* ---------- Derived state ---------- */

const activeImage = () => state.images.find((im) => im.id === state.settings.active_image_id);
const viewedImage = () => state.images.find((im) => im.id === viewId) || activeImage() || state.images[0];
const bookOf = (id) => state.books.find((b) => b.doc_id === id);
const bookImages = (id) =>
  state.images
    .filter((im) => im.book_id === id)
    .sort((a, b) => a.progress - b.progress || a.created_at.localeCompare(b.created_at));

function isDisplayed(image) {
  if (!image) return false;
  if (!state.status.frame_configured) return image.id === state.settings.active_image_id;
  return image.id === state.settings.frame_image_id && state.frame_session.active
    && state.status.frame_reachable && state.status.frame_art_mode_on;
}

function displayInfo() {
  const s = state.status;
  if (!s.frame_configured) {
    return ["Browser display", s.tv_clients_connected ? "Connected" : "Not open on any screen"];
  }
  if (!s.frame_reachable) return ["The Frame", "Not reachable"];
  return ["The Frame", s.frame_art_mode_on ? "Art Mode is on" : "Art Mode is off"];
}

/* ---------- Rendering ---------- */

function render() {
  renderNotice();
  $("playerOffline").hidden = Boolean(state) || !offline;
  if (!state) return;
  renderPlayer();
  renderSession();
  if ($("moreSheet").open) renderDetail();
  renderPictures();
  renderBooks();
  renderSettings();
  if ($("paintSheet").open) renderPaintSheet();
}

function renderNotice() {
  const message = offline && state
    ? t("Can’t reach ReadFrame. Check that you’re on your home network or VPN.")
    : serverMessage(state?.status.last_error);
  document.querySelectorAll("[data-notice]").forEach((el) => {
    if (el.textContent !== message) el.textContent = message;
    el.hidden = !message;
  });
}

function setArt(image) {
  const art = $("artImg");
  if (art.dataset.id === image.id) return;
  art.dataset.id = image.id;
  art.alt = image.scene_title;
  art.src = fileUrl(image, "thumb");
  const sharp = new Image();
  sharp.onload = () => { if (art.dataset.id === image.id) art.src = sharp.src; };
  sharp.src = fileUrl(image, "tv");
}

function renderPlayer() {
  const image = viewedImage();
  const [name, status] = displayInfo();
  $("displayName").textContent = t(name);
  $("displayState").textContent = t(status);
  $("checkFrame").hidden = !state.status.frame_configured;
  $("reconnect").hidden = !state.status.frame_configured || state.status.frame_reachable;
  const busy = pendingPaint || Boolean(state.status.generating_book_id);
  $("paintLabel").hidden = !image && !busy;
  $("paintLabel").disabled = busy;
  $("paintLabel").textContent = t(busy ? "Painting" : "New picture");
  if (busy && bookOf(state.status.generating_book_id)) {
    $("paintLabel").textContent += " · " + bookOf(state.status.generating_book_id).title;
  }
  $("restoreBtn").hidden = !state.frame_session.active;
  $("playerEmpty").hidden = Boolean(image);
  const own = image && !viewId && state.status.frame_configured && !state.frame_session.active
    && !state.status.tv_clients_connected;
  $("ownArt").hidden = !own;
  $("ownMessage").textContent = t(state.status.frame_reachable
    ? "No ReadFrame picture on the Frame." : "No connection to the Frame.");
  $("playerBody").hidden = !image || own;
  if (!image || own) return;

  setArt(image);
  $("sceneTitle").textContent = image.scene_title;
  $("sceneBook").textContent = image.book_title + " · " + t("{0} read", pct(bookOf(image.book_id)?.reading_progress));
  $("favBtn").setAttribute("aria-pressed", image.favorite);

  const siblings = bookImages(image.book_id);
  const index = siblings.findIndex((im) => im.id === image.id);
  $("prevBtn").disabled = index <= 0;
  $("nextBtn").disabled = index >= siblings.length - 1;
  renderScrub(image, siblings);

  $("position").textContent = (index + 1) + " / " + siblings.length;
  $("showBtn").hidden = isDisplayed(image);
  $("showBtn").querySelector("span").textContent = showLabel();
}

function showLabel() {
  return t(state.status.frame_configured ? "Show on Frame" : "Show on display");
}

function quota() {
  return t("{0} of {1} attempts today", state.generations_today, state.settings.daily_limit);
}

function sessionText() {
  const { settings, status, books, generations_today: used } = state;
  if (settings.paused) return t("Off") + " · " + quota();
  if (!books.some((b) => b.enabled)) return t("Switch on a book in Books first");
  if (used >= settings.daily_limit) return t("Daily limit reached");
  if (!status.tv_clients_connected && !(status.frame_reachable && status.frame_art_mode_on)) {
    return t(status.frame_configured ? "On, waiting for the Frame’s Art Mode" : "On, waiting for the browser display");
  }
  return t("Stops after {0} min without reading progress.", settings.session_idle_minutes);
}

function renderSession() {
  $("session").hidden = false;
  $("sessionSwitch").checked = !state.settings.paused;
  const text = sessionText();
  if ($("sessionText").textContent !== text) $("sessionText").textContent = text;
}

function renderScrub(image, siblings) {
  const read = Number(bookOf(image.book_id)?.reading_progress || 0);
  const width = $("scrub").clientWidth;
  $("scrub").setAttribute("aria-valuenow", Math.round(image.progress * 100));
  $("scrub").setAttribute("aria-valuetext", `${image.scene_title}, ${pct(image.progress)}`);
  $("readText").textContent = t("You’re at {0}", pct(read));
  $("countText").textContent = t(siblings.length === 1 ? "1 picture" : "{0} pictures", siblings.length);
  if (!width || !changed("scrub", width, read, image.id, siblings.map((im) => [im.id, im.progress]))) return;

  $("readFill").style.width = `${Math.min(100, read * 100)}%`;
  $("ticks").replaceChildren(...siblings.map((im) => {
    const tick = document.createElement("i");
    tick.style.left = `${im.progress * 100}%`;
    return tick;
  }));

  // Thumbnails for the current picture and every other one that fits without overlapping.
  const place = (im, half) => Math.max(half, Math.min(width - half, im.progress * width));
  const placed = [{ im: image, x: place(image, 34), half: 34 }];
  for (const im of [...siblings].reverse()) {
    const x = place(im, 23);
    if (placed.every((p) => Math.abs(p.x - x) >= p.half + 27)) placed.push({ im, x, half: 23 });
  }
  $("marks").replaceChildren(...placed.map(({ im, x }) => {
    const mark = new Image();
    mark.classList.toggle("on", im === image);
    mark.style.left = `${x}px`;
    mark.src = fileUrl(im, "thumb");
    mark.alt = "";
    mark.draggable = false;
    return mark;
  }));
}

function renderPictures() {
  const books = [...new Map(state.images.map((im) => [im.book_id, im.book_title]))];
  if (!books.some(([id]) => id === filter)) filter = "";
  if (changed("chips", books)) {
    $("bookFilter").innerHTML = [["", t("All books")], ...books]
      .map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join("");
  }
  $("bookFilter").value = filter;
  $("stars").setAttribute("aria-pressed", favourites);
  $("stars").textContent = (favourites ? "★ " : "☆ ") + t("Favourites");
  $("chips").hidden = !state.images.length;
  const images = state.images.filter((im) => (!filter || im.book_id === filter) && (!favourites || im.favorite));
  const displayed = state.images.find(isDisplayed)?.id;
  if (!changed("grid", displayed, images.map((im) => [im.id, im.scene_title, im.book_title, im.favorite]), state.images.length)) return;
  $("grid").innerHTML = images.map((im) => {
    const badge = im.id === displayed ? t(", on display") : "";
    return `<button type="button" data-image="${esc(im.id)}" aria-label="${esc(im.scene_title + ", " + im.book_title + badge)}">
      <img src="${fileUrl(im, "thumb")}" alt="" loading="lazy" />
      ${im.favorite ? "★ " : ""}${esc(im.scene_title)}
      <small>${esc(im.book_title + badge)}</small></button>`;
  }).join("");
  $("gridEmpty").hidden = images.length > 0;
  $("gridEmpty").innerHTML = state.images.length
    ? `${t("No favourites in this selection.")}<br><button id="resetFilter">${t("Show all pictures")}</button>`
    : `${t("Nothing painted yet")}<br><a href="#books">${t("Choose a book")}</a>`;
}

$("bookFilter").onchange = (event) => { filter = event.target.value; renderPictures(); };
$("stars").onclick = () => { favourites = !favourites; renderPictures(); };
$("gridEmpty").onclick = (event) => {
  if (event.target.id === "resetFilter") { favourites = false; filter = ""; renderPictures(); }
};

function renderBooks() {
  $("syncText").textContent = state.status.last_sync_at
    ? t("Synced with Readwise {0}. Tap a book to change its style.", ago(state.status.last_sync_at))
    : t("Switch on the books you want pictures for.");
  $("bookSearch").hidden = state.books.length <= 8;
  const query = $("bookSearch").value.trim().toLowerCase();
  const books = state.books.filter((b) => `${b.title} ${b.author}`.toLowerCase().includes(query));
  const rows = books.map((b) => [b.doc_id, b.title, b.author, b.enabled, b.style, pct(b.reading_progress)]);
  if (!changed("books", query, state.status.readwise_configured, rows)) return;
  const row = (b) => {
    const read = b.reading_progress > 0 ? t("{0} read", pct(b.reading_progress)) : t("Not started");
    return `
      <div class="book">
        <button class="book-open" type="button" data-book="${esc(b.doc_id)}">
          <span><b>${esc(b.title)}</b><small>${esc(b.author)}</small><small>${read}${b.enabled ? `, ${esc(styleName(b.style))}` : ""}</small></span>
        </button>
        <input type="checkbox" role="switch" class="switch" data-toggle="${esc(b.doc_id)}" aria-label="${esc(t("Paint {0}", b.title))}" ${b.enabled ? "checked" : ""} />
      </div>`;
  };
  const group = (title, list) => (list.length ? `<h2 class="group">${t(title)}</h2>${list.map(row).join("")}` : "");
  let html = group("Painted while you read", books.filter((b) => b.enabled)) + group("Other books", books.filter((b) => !b.enabled));
  if (!html) {
    html = `<p class="empty">${
      query ? t("No book matches your search.")
      : state.status.readwise_configured ? t("No EPUBs found in Readwise. Add one there, then tap Sync.")
      : t("Readwise isn’t connected. Add READWISE_TOKEN to your server’s .env file and restart.")
    }</p>`;
  }
  $("bookList").innerHTML = html;
}

const SETTINGS = {
  "set-interval": ["interval_minutes", (s) => s.interval_minutes, Number],
  "set-delta": ["min_progress_delta", (s) => Number((s.min_progress_delta * 100).toFixed(2)), (v) => Number(v) / 100],
  "set-limit": ["daily_limit", (s) => s.daily_limit, Number],
  "set-size": ["image_size", (s) => s.image_size, String],
  "set-idle": ["session_idle_minutes", (s) => s.session_idle_minutes, Number],
  "set-dim": ["night_dim_enabled", (s) => s.night_dim_enabled, Boolean],
};

const drafts = new Set();

function updateDraftNotice() {
  $("draftNotice").hidden = !drafts.size;
  const message = drafts.has("set-limit")
    ? t("Unsaved changes. Last confirmed daily limit: {0}.", state.settings.daily_limit)
    : t("Unsaved changes.");
  if ($("draftMessage").textContent !== message) $("draftMessage").textContent = message;
}

function renderSettings() {
  if (!$("draftNotice").hidden) updateDraftNotice();
  for (const [id, [, read]] of Object.entries(SETTINGS)) {
    if (drafts.has(id)) continue;
    const el = $(id);
    if (el.type === "checkbox") el.checked = read(state.settings);
    else if (el !== document.activeElement) el.value = read(state.settings);
    el.disabled = false;
  }
  const s = state.status;
  const [, display] = displayInfo();
  $("deviceSummary").textContent = t(display);
  $("limitSummary").textContent = state.generations_today + " / " + state.settings.daily_limit;
  $("backupSummary").textContent = s.backup?.at
    ? t(s.backup.failed ? "Failed" : "Verified") + " · " + when(s.backup.at) : t("Pending");
  const rows = [
    ["The Frame", s.frame_configured ? t(display) : t("Not set up")],
    ["Browser displays open", s.tv_clients_connected],
    ["Readwise", s.readwise_configured ? (s.last_sync_at ? t("Synced {0}", ago(s.last_sync_at)) : t("Not synced yet")) : t("Not set up")],
    ["Gemini", s.gemini_configured ? t("Ready") : t("Not set up")],
    ["Pictures today", quota()],
  ];
  if (changed("connections", rows)) {
    $("connections").innerHTML = rows.map(([k, v]) => `<div class="row"><dt>${t(k)}</dt><dd>${esc(v)}</dd></div>`).join("");
  }
}

function renderPaintSheet() {
  const book = bookOf(paintBookId);
  if (!book) return;
  const { generations_today: used, settings, status } = state;
  $("paintTitle").textContent = t("New picture for {0}", book.title);
  $("paintLead").textContent = book.reading_progress > 0
    ? t("Uses only what you’ve read, up to {0}. The style also applies to automatic pictures.", pct(book.reading_progress))
    : t("Start reading first. There’s nothing to paint at 0%.");
  if (changed("styles", book.doc_id, book.style)) {
    $("styleTiles").innerHTML = STYLES.map(([value, label]) => {
      const on = value === book.style;
      return `<button type="button" role="radio" class="style" data-style="${value}" aria-checked="${on}" tabindex="${on ? 0 : -1}">
        ${value === "auto" ? "" : `<img src="/static/styles/${value}.jpg" alt="" />`}<span>${t(label)}</span></button>`;
    }).join("");
  }
  $("paintEnabled").checked = book.enabled;
  $("bookPictures").hidden = !bookImages(book.doc_id).length;

  const limit = used >= settings.daily_limit;
  $("paintQuota").textContent = !status.gemini_configured
    ? t("Gemini isn’t connected. Add GEMINI_API_KEY to your server’s .env file and restart.")
    : limit ? t("Daily limit reached") : quota();
  const go = $("paintGo");
  go.disabled = savingBook || pendingPaint || limit || !status.gemini_configured || !book.reading_progress || Boolean(status.generating_book_id);
  go.querySelector("span").textContent = t(status.generating_book_id ? "Painting" : "Paint (paid)");
}

/* ---------- Navigation ---------- */

function currentRoute() {
  const hash = location.hash.slice(1).split("/")[0];
  if (hash === "now" || PAGES.includes(hash)) return hash;
  return "now";
}

function route() {
  const page = currentRoute();
  if (page !== "now") viewId = null;
  $("player").hidden = page !== "now";
  if (document.body.dataset.route !== page) window.scrollTo(0, 0);
  document.body.dataset.route = page;
  PAGES.forEach((p) => { $(`page-${p}`).hidden = p !== page; });
  document.querySelectorAll("[data-tab]").forEach((el) => {
    if (el.dataset.tab === page) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  if (state) {
    renderPlayer();
    routeDetail();
  }
}

function routeDetail() {
  const [, kind, id] = location.hash.split("/");
  if (kind !== "picture") $("moreSheet").close();
  if (kind !== "book") $("paintSheet").close();
  if (kind === "picture") {
    const image = state.images.find((im) => encodeURIComponent(im.id) === id);
    if (image) openDetail(image.id);
  }
  if (kind === "book") {
    const book = state.books.find((b) => encodeURIComponent(b.doc_id) === id);
    if (book) openPaintSheet(book.doc_id);
  }
}

function browse(step) {
  const image = viewedImage();
  if (!image) return;
  const siblings = bookImages(image.book_id);
  const next = siblings[siblings.findIndex((im) => im.id === image.id) + step];
  if (!next) return;
  viewId = next.id;
  renderPlayer();
}

/* ---------- Actions ---------- */

function openPaintSheet(bookId) {
  paintBookId = bookId;
  renderPaintSheet();
  $("paintSheet").showModal();
}

async function patchBook(id, body) {
  if (savingBook) return;
  savingBook = true;
  $("styleTiles").inert = $("paintEnabled").disabled = $("paintGo").disabled = true;
  for (const toggle of document.querySelectorAll("[data-toggle]")) toggle.disabled = true;
  try {
    apply(await api(`/api/books/${encodeURIComponent(id)}`, "PATCH", body));
  } finally {
    savingBook = $("styleTiles").inert = $("paintEnabled").disabled = false;
    for (const toggle of document.querySelectorAll("[data-toggle]")) {
      toggle.disabled = false;
      toggle.checked = bookOf(toggle.dataset.toggle).enabled;
    }
  }
}

async function paint(bookId) {
  if (pendingPaint || !$("paintSheet").open || $("paintGo").disabled) return;
  pendingPaint = true;
  $("paintSheet").close();
  location.hash = "now";
  requestSeq += 1;
  state.status.generating_book_id = bookId;
  viewId = null;
  render();
  schedulePoll();
  try {
    const result = await api(`/api/books/${encodeURIComponent(bookId)}/generate`, "POST", { sync_first: true });
    viewId = null;
    apply(result.state);
    toast(t("Painted “{0}”", result.image.scene_title));
  } catch (error) {
    // A phone that slept loses the request, but the server keeps painting; polling picks it up.
    toast(error instanceof TypeError ? t("Connection lost. Check Pictures before trying again.") : errorText(error));
    await refresh();
  } finally {
    pendingPaint = false;
    render();
  }
  schedulePoll();
}

document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-paint], [data-image], [data-book], [data-style]");
  if (!el || !state) return;
  if ("paint" in el.dataset) {
    const image = viewedImage();
    if (image) location.hash = "now/book/" + encodeURIComponent(image.book_id);
  } else if (el.dataset.image) {
    location.hash = "pictures/picture/" + encodeURIComponent(el.dataset.image);
  } else if (el.dataset.book) {
    location.hash = "books/book/" + encodeURIComponent(el.dataset.book);
  } else if (el.dataset.style) {
    act(null, async () => {
      await patchBook(paintBookId, { style: el.dataset.style });
      if ($("paintSheet").open) $("styleTiles").querySelector('[aria-checked="true"]')?.focus();
    });
  }
});

document.addEventListener("input", ({ target }) => {
  if (SETTINGS[target.id]) drafts.add(target.id);
});

function saveSettings(ids) {
  const changes = {};
  for (const id of ids) {
    const el = $(id);
    const [key, , write] = SETTINGS[id];
    const raw = el.type === "checkbox" ? el.checked : el.value;
    if (raw === "" || !el.checkValidity()) {
      toast(raw === "" ? t("Enter a number") : t("Enter a number from {0} to {1}", el.min, el.max));
      el.focus();
      return;
    }
    changes[key] = write(raw);
  }
  act($("saveDraft"), async () => {
    let next;
    try {
      next = await api("/api/settings", "PATCH", changes);
    } catch (error) {
      updateDraftNotice();
      throw error;
    }
    for (const id of ids) {
      const el = $(id);
      const [key, , write] = SETTINGS[id];
      if (write(el.type === "checkbox" ? el.checked : el.value) === changes[key]) drafts.delete(id);
    }
    updateDraftNotice();
    apply(next);
    toast(t("Saved"));
  });
}

$("saveDraft").onclick = () => saveSettings([...drafts]);

document.addEventListener("change", (event) => {
  const el = event.target;
  if (!state || document.body.classList.contains("locked")) return;
  if (el.dataset.toggle) {
    act(null, () => patchBook(el.dataset.toggle, { enabled: el.checked }));
  } else if (el.id === "paintEnabled") {
    act(null, () => patchBook(paintBookId, { enabled: el.checked }));
  } else if (SETTINGS[el.id] && $("draftNotice").hidden) {
    saveSettings([el.id]);
  }
});

$("styleTiles").addEventListener("keydown", (event) => {
  const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  const tiles = [...$("styleTiles").children];
  tiles[(tiles.indexOf(document.activeElement) + step + tiles.length) % tiles.length].click();
});

$("paintGo").addEventListener("click", () => paint(paintBookId));
$("prevBtn").addEventListener("click", () => browse(-1));
$("nextBtn").addEventListener("click", () => browse(1));
$("history").ontoggle = () => state && renderPlayer();
$("bookPictures").onclick = () => {
  filter = paintBookId;
  favourites = false;
  $("paintSheet").close();
  renderPictures();
  location.hash = "pictures";
};
$("bookSearch").addEventListener("input", () => state && renderBooks());

function favourite(button, image) {
  act(button, async () =>
    apply(await api(`/api/images/${encodeURIComponent(image.id)}/favorite`, "PATCH", { favorite: !image.favorite })));
}

function show(button, image) {
  act(button, async () => {
    const result = await api(`/api/images/${encodeURIComponent(image.id)}/show`, "POST");
    viewId = null;
    $("moreSheet").close();
    location.hash = "now";
    apply(result.state);
    const s = state.status;
    if (!s.frame_configured) toast(t(s.tv_clients_connected ? "Shown on the browser display" : "Selected. No browser display connected."));
    else if (!s.frame_reachable) toast(t("The Frame isn’t reachable, so the picture wasn’t sent"));
    else if (!s.frame_art_mode_on) toast(t("Switch the Frame to Art Mode, then show the picture again"));
    else if (isDisplayed(image)) toast(t("Shown on your Frame"));
  });
}

$("favBtn").onclick = () => favourite($("favBtn"), viewedImage());
$("showBtn").onclick = () => show($("showBtn"), viewedImage());

$("restoreBtn").addEventListener("click", () => act($("restoreBtn"), async () => {
  viewId = null;
  if (!state.settings.paused) apply(await api("/api/settings", "PATCH", { paused: true }));
  apply(await api("/api/frame/session/end", "POST"));
  toast(state.frame_session.active
    ? t("Restore pending. Try again when Art Mode is available.")
    : t("Your own art is back"));
}));

async function setPainting(on) {
  apply(await api("/api/settings", "PATCH", { paused: !on }));
  toast(on ? t("Painting started") : t("Painting stopped"));
}
$("sessionSwitch").addEventListener("change", () =>
  act($("sessionSwitch"), () => setPainting($("sessionSwitch").checked)));

for (const button of [$("checkFrame"), $("reconnect")]) {
  button.onclick = () => act(button, async () => {
    apply(await api("/api/frame/check", "POST"));
    toast(t(displayInfo()[1]));
  });
}

$("retryBtn").addEventListener("click", () => act($("retryBtn"), refresh));

$("syncBtn").addEventListener("click", () => act($("syncBtn"), async () => {
  apply(await api("/api/sync", "POST"));
  toast(t("Synced with Readwise"));
}));

function detailImage() {
  return state.images.find((im) => im.id === $("deleteBtn").dataset.id);
}

function renderDetail() {
  const image = detailImage();
  if (!image) return $("moreSheet").close();
  $("moreTitle").textContent = image.scene_title;
  $("moreLead").textContent = [image.book_title, pct(image.progress), styleName(image.style), when(image.created_at)].join(" · ");
  $("detailFav").textContent = t(image.favorite ? "★ Remove from favourites" : "☆ Add to favourites");
  $("detailShow").hidden = isDisplayed(image);
  $("detailShow").textContent = showLabel();
}

function openDetail(id) {
  deleteArmed = false;
  $("deleteBtn").dataset.id = id;
  $("detailArt").src = fileUrl(detailImage(), "tv");
  $("deleteBtn").querySelector("span").textContent = t("Delete picture");
  renderDetail();
  $("moreSheet").showModal();
}

$("detailFav").onclick = () => favourite($("detailFav"), detailImage());
$("detailShow").onclick = () => show($("detailShow"), detailImage());
$("moreBtn").onclick = () => { location.hash = "now/picture/" + encodeURIComponent(viewedImage().id); };
$("detailHistory").onclick = () => {
  viewId = detailImage().id;
  $("moreSheet").close();
  location.hash = "now";
  $("history").open = true;
  renderPlayer();
};

$("deleteBtn").addEventListener("click", () => {
  if (!deleteArmed) {
    deleteArmed = true;
    $("deleteBtn").querySelector("span").textContent = t("Tap again to delete it for good");
    return;
  }
  $("moreSheet").close();
  act($("deleteBtn"), async () => {
    const { id } = $("deleteBtn").dataset;
    const onFrame = state.frame_session.active && id === state.settings.frame_image_id;
    const next = await api(`/api/images/${encodeURIComponent(id)}`, "DELETE");
    viewId = null;
    apply(next);
    toast(t("Picture deleted"));
    if (!onFrame) return;
    // The Frame still shows the deleted picture: send the new current one, or restore the user's art.
    const image = activeImage();
    apply(image
      ? (await api(`/api/images/${encodeURIComponent(image.id)}/show`, "POST")).state
      : await api("/api/frame/session/end", "POST"));
  });
});

/* ---------- Optional account ---------- */

let account = {};
let accessMode;
let pendingAccess;
let finishAccess;

async function accountRequest(action = "", body, method = "POST") {
  const res = await fetch("/api/account" + action, body ? {
    method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  } : { cache: "no-store" });
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.detail || "Check your details."), { status: res.status });
  return data;
}

async function updateAccount() {
  account = await accountRequest();
  renderAccount();
}

function renderAccount() {
  if (!("protected" in account)) return;
  $("accountSummary").textContent = account.username || t(account.configured ? "Sign in" : "Set up account");
  const policy = account.protected ? t("Shared token access remains available.")
    : t("Open access. An account is optional and does not lock the app.");
  $("accessNote").textContent = account.username
    ? t("Signed in as {0}. Sign in again after 90 days without use. {1}", account.username, policy) : policy;
  $("accountAction").hidden = false;
  $("accountAction").textContent = account.username ? t("Change password") : account.configured ? t("Sign in") : t("Set up account");
  $("logout").hidden = !account.username;
  $("manageKeys").hidden = !account.username;
}

async function keyAction(work) {
  $("keyError").textContent = "";
  $("createKey").disabled = $("closeKeys").disabled = $("keyList").inert = true;
  try {
    await work();
  } catch (error) {
    $("keyError").textContent = errorText(error);
    if (error.status === 401) await updateAccount().catch(() => {});
  } finally {
    $("createKey").disabled = $("closeKeys").disabled = $("keyList").inert = false;
  }
}

async function listKeys() {
  const keys = await accountRequest("/keys");
  $("keyList").replaceChildren();
  for (const key of keys) {
    const row = document.createElement("div");
    row.className = "row";
    const name = document.createElement("span");
    name.textContent = key.name;
    const used = document.createElement("small");
    used.textContent = key.last_used ? t("Last used") + " " + new Date(key.last_used).toLocaleString(locale()) : t("Never used");
    name.append(used);
    const revoke = document.createElement("button");
    revoke.type = "button";
    revoke.textContent = t("Revoke");
    revoke.onclick = () => {
      if (confirm(t("Revoke the key for {0}?", key.name))) keyAction(async () => {
        await accountRequest("/keys/" + key.id, {}, "DELETE");
        row.remove();
        toast(t("Key revoked"));
      });
    };
    row.append(name, revoke);
    $("keyList").append(row);
  }
}

$("manageKeys").onclick = () => {
  $("keyList").replaceChildren();
  $("keyResult").hidden = true;
  $("keyList").hidden = $("keyNameLabel").hidden = $("createKey").hidden = false;
  $("keySheet").showModal();
  keyAction(listKeys);
};
$("keySheet").oncancel = (event) => { if ($("closeKeys").disabled) event.preventDefault(); };
$("closeKeys").onclick = () => $("keySheet").close();
$("keySheet").onclose = () => {
  const draft = $("locked").open ? $("keyName").value : "";
  $("keyForm").reset();
  $("keyName").value = draft;
  $("keyList").replaceChildren();
};
$("newKey").onclick = () => $("newKey").select();
$("keyForm").onsubmit = (event) => {
  event.preventDefault();
  if ($("createKey").disabled || $("createKey").hidden) return;
  keyAction(async () => {
    const result = await accountRequest("/keys", { name: $("keyName").value });
    $("keyList").hidden = $("keyNameLabel").hidden = $("createKey").hidden = true;
    $("keyResult").hidden = false;
    $("newKey").value = result.key;
    $("newKey").select();
  });
};

function accessFields(mode) {
  accessMode = mode;
  const token = mode === "token";
  const setup = mode === "setup";
  $("accessError").textContent = "";
  $("accessTitle").textContent = $("accessSubmit").textContent = token ? t("Unlock") : setup ? t("Set up account") : t("Sign in");
  $("accessLead").textContent = token ? t("Use READFRAME_API_TOKEN from your server. This device remembers it.")
    : setup ? t("Read setup-code in your server’s data folder. Choose a password of at least 12 characters.")
    : t("Use your ReadFrame account. This device stays signed in for 90 days after your last visit.");
  for (const [id, show] of Object.entries({ setupCode: setup, username: !token, password: !token, tokenInput: token })) {
    $(id).disabled = $(id).parentElement.hidden = !show;
  }
  $("password").autocomplete = setup ? "new-password" : "current-password";
  $("password").minLength = setup ? 12 : 1;
  $("switchAccess").hidden = !account.protected;
  $("switchAccess").textContent = token ? (account.configured ? t("Sign in with password") : t("Set up account")) : t("Use access token");
}

function lock() {
  if ($("locked").open) return;
  $("keySheet").close();
  clearTimeout(pollTimer);
  $("toast").hidePopover();
  // Hiding a focused input can fire change. Keep that draft local.
  document.body.classList.add("locked");
  $("locked").showModal();
}

$("locked").oncancel = (event) => event.preventDefault();
$("resume").onclick = async () => {
  if (await unlock()) await refresh();
};

function unlock(mode) {
  if (!pendingAccess) {
    pendingAccess = new Promise((resolve) => { finishAccess = resolve; });
    accessFields(mode || (account.configured ? "login" : "token"));
    $("cancelAccess").hidden = !state;
    $("accessSheet").showModal();
  }
  return pendingAccess;
}

$("switchAccess").onclick = () => accessFields(accessMode === "token" ? (account.configured ? "login" : "setup") : "token");
$("cancelAccess").onclick = () => $("accessSheet").close();
$("accessSheet").oncancel = (event) => { if (!state || $("accessSubmit").disabled) event.preventDefault(); };
$("accessSheet").onclose = () => {
  $("accessForm").reset();
  const accepted = $("accessSheet").returnValue === "ok";
  if (accepted && $("locked").open) {
    $("locked").close();
    document.body.classList.remove("locked");
    updateDraftNotice();
    schedulePoll();
  }
  finishAccess(accepted);
  $("accessSheet").returnValue = "";
  pendingAccess = null;
};
$("accessForm").onsubmit = async (event) => {
  event.preventDefault();
  if ($("accessSubmit").disabled) return;
  $("accessSubmit").disabled = $("switchAccess").disabled = $("cancelAccess").disabled = true;
  try {
    if (accessMode === "token") {
      const token = $("tokenInput").value.trim();
      const res = await fetch("/api/state", { headers: { "X-API-Token": token } });
      if (!res.ok) throw new Error("Check the access token.");
      localStorage.setItem(TOKEN_KEY, token);
    } else {
      await accountRequest("/" + accessMode, {
        username: $("username").value, password: $("password").value, code: $("setupCode").value,
      });
      localStorage.removeItem(TOKEN_KEY);
    }
    await updateAccount().catch(() => {});
    $("accessSheet").close("ok");
  } catch (error) {
    $("accessError").textContent = errorText(error);
  } finally {
    $("accessSubmit").disabled = $("switchAccess").disabled = $("cancelAccess").disabled = false;
  }
};

$("accountAction").onclick = async () => {
  if (!account.username) await unlock(account.configured ? "login" : "setup");
  else $("changeSheet").showModal();
};
$("logout").onclick = () => act($("logout"), async () => {
  await accountRequest("/logout", {});
  localStorage.removeItem(TOKEN_KEY);
  location.reload();
});
$("cancelChange").onclick = () => $("changeSheet").close();
$("changeSheet").onclose = () => {
  $("changeForm").reset();
  $("changeError").textContent = "";
};
$("changeForm").onsubmit = async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  try {
    await accountRequest("/password", { password: $("currentPassword").value, new_password: $("newPassword").value });
    $("changeSheet").close();
    toast(t("Password changed"));
  } catch (error) {
    if (error.status === 401) {
      if (account.protected) lock();
      await unlock("login");
    }
    $("changeError").textContent = error.status === 401 ? t("Check your entries and save again.") : errorText(error);
  } finally {
    button.disabled = false;
  }
};

// Tapping the dimmed area around a sheet closes it.
document.querySelectorAll("#paintSheet, #moreSheet").forEach((sheet) => {
  sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.close(); });
  sheet.addEventListener("close", () => {
    const kind = sheet.id === "paintSheet" ? "book" : "picture";
    if (!sheet.open && location.hash.split("/")[1] === kind) {
      history.replaceState(null, "", "#" + currentRoute());
    }
  });
});

/* ---------- Gestures ---------- */

let touchStart = null;
$("art").addEventListener("pointerdown", (event) => { touchStart = [event.clientX, event.clientY]; });
$("art").addEventListener("pointercancel", () => { touchStart = null; });
$("art").addEventListener("pointerup", (event) => {
  if (!touchStart) return;
  const dx = event.clientX - touchStart[0];
  const dy = event.clientY - touchStart[1];
  touchStart = null;
  if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.5) browse(dx < 0 ? 1 : -1);
});

function scrubTo(event) {
  const image = viewedImage();
  const box = $("scrub").getBoundingClientRect();
  const at = (event.clientX - box.left) / box.width;
  const nearest = bookImages(image.book_id).reduce((a, b) =>
    Math.abs(b.progress - at) < Math.abs(a.progress - at) ? b : a);
  if (nearest.id === image.id) return;
  viewId = nearest.id;
  renderPlayer();
}
$("scrub").addEventListener("pointerdown", (event) => {
  $("scrub").setPointerCapture(event.pointerId);
  scrubTo(event);
});
$("scrub").addEventListener("pointermove", (event) => {
  if ($("scrub").hasPointerCapture(event.pointerId)) scrubTo(event);
});
$("scrub").addEventListener("keydown", (event) => {
  const step = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  browse(step);
});

/* ---------- Start ---------- */

// App shortcuts open /?painting=start or /?painting=stop. Dropping the query keeps a
// later reload from repeating the action.
let launchAction = new URLSearchParams(location.search).get("painting");
if (location.search || location.pathname !== "/") history.replaceState(null, "", "/" + location.hash);

async function runLaunchAction() {
  if (document.prerendering || document.hidden) return;
  const action = launchAction;
  if (!["start", "stop"].includes(action) || (!state && !offline)) return; // Token still missing.
  launchAction = null;
  if (offline) toast(t("Offline. Painting setting unchanged."));
  else await act(null, () => setPainting(action === "start"));
}

document.addEventListener("prerenderingchange", runLaunchAction);
window.addEventListener("hashchange", route);
document.querySelector('[data-tab="now"]').onclick = () => {
  viewId = null;
  if (state) renderPlayer();
};
document.querySelector(".skip").onclick = (event) => {
  event.preventDefault();
  $("content").focus();
};
window.addEventListener("resize", () => state && renderPlayer());

document.addEventListener("visibilitychange", async () => {
  if (!document.hidden) {
    await refresh();
    await runLaunchAction();
  }
  schedulePoll();
});

translate();
route();
$("startup").remove();
$("browse").hidden = false;
fetch("/api/health").then((res) => res.json()).then((data) => {
  $("version").textContent = data.version ? "v" + data.version : "";
}).catch(() => {});
updateAccount().catch(() => {}).then(refresh).then(() => {
  if (state) routeDetail();
  return runLaunchAction();
}).then(schedulePoll);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
