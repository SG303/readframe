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
const desktop = window.matchMedia("(min-width: 1000px)");

let state = null;
let viewId = null; // Picture browsed to in the player; null follows the displayed one.
let filter = "all"; // "all", "favourites" or a book id.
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

const pct = (value) => `${Math.round(Number(value || 0) * 100)}%`;
const fileUrl = (image, size) => `/api/images/${encodeURIComponent(image.id)}/file?size=${size}&private=1`;
const styleName = (value) =>
  value === "auto" ? "Automatic style" : STYLES.find(([key]) => key === value)?.[1] || value;
const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

function when(iso) {
  return new Date(iso).toLocaleString("en-GB", {
    day: "numeric", month: "long", hour: "2-digit", minute: "2-digit",
  });
}

function ago(iso) {
  const minutes = Math.round((Date.now() - new Date(iso)) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${plural(minutes, "minute")} ago`;
  if (minutes < 1440) return `${plural(Math.round(minutes / 60), "hour")} ago`;
  return `on ${when(iso)}`;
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
    if (!offline && error.message !== "Access token needed") toast(error.message);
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
    toast(error instanceof TypeError ? "Can’t reach ReadFrame" : error.message);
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
  if (!image || image.id !== state.settings.active_image_id) return false;
  return state.status.frame_configured ? state.frame_session.active : true;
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
  renderMini();
  renderPictures();
  renderBooks();
  renderSettings();
  if ($("paintSheet").open) renderPaintSheet();
}

function renderNotice() {
  const message = offline
    ? "Can’t reach ReadFrame. Check that you’re on your home network or VPN."
    : state?.status.last_error || "";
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
  $("glow").src = fileUrl(image, "thumb");
  const sharp = new Image();
  sharp.onload = () => { if (art.dataset.id === image.id) art.src = sharp.src; };
  sharp.src = fileUrl(image, "tv");
}

function renderPlayer() {
  const image = viewedImage();
  $("playerBody").hidden = !image;
  $("playerEmpty").hidden = Boolean(image);
  $("moreBtn").style.visibility = image ? "visible" : "hidden";
  const [name, status] = displayInfo();
  $("displayName").textContent = name;
  $("displayState").textContent = status;
  if (!image) {
    $("glow").removeAttribute("src");
    delete $("artImg").dataset.id;
    return;
  }

  setArt(image);
  $("sceneTitle").textContent = image.scene_title;
  $("sceneBook").textContent = image.book_title;
  $("favBtn").setAttribute("aria-pressed", image.favorite);

  const siblings = bookImages(image.book_id);
  const index = siblings.findIndex((im) => im.id === image.id);
  $("prevBtn").disabled = index <= 0;
  $("nextBtn").disabled = index >= siblings.length - 1;
  renderScrub(image, siblings);

  const busy = Boolean(state.status.generating_book_id);
  document.querySelectorAll("[data-paint]").forEach((el) => {
    el.disabled = busy;
    el.classList.toggle("busy", busy);
  });
  $("paintLabel").textContent = busy ? "Painting" : "New picture";

  const shown = isDisplayed(image);
  $("showBtn").hidden = shown;
  $("showBtn").querySelector("span").textContent = state.status.frame_configured ? "Show on Frame" : "Show on display";
  $("restoreBtn").hidden = !(shown && state.frame_session.active);
}

function sessionText() {
  const { settings, status, books, generations_today: used } = state;
  if (settings.paused) return "Off. Reading paints nothing.";
  if (!books.some((b) => b.enabled)) return "Switch on a book in Books first";
  if (used >= settings.daily_limit) return `All ${settings.daily_limit} pictures for today are used`;
  if (!status.tv_clients_connected && !(status.frame_reachable && status.frame_art_mode_on)) {
    return status.frame_configured ? "On, waiting for the Frame’s Art Mode" : "On, waiting for the browser display";
  }
  return `On. Stops after ${settings.session_idle_minutes} min without reading.`;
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
  $("readText").textContent = `You’re at ${pct(read)}`;
  $("countText").textContent = plural(siblings.length, "picture");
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

function renderMini() {
  const image = activeImage();
  const painting = bookOf(state.status.generating_book_id);
  $("mini").hidden = !image;
  if (!image) return;
  $("miniTitle").textContent = painting ? `Painting ${painting.title}` : image.scene_title;
  let sub = "Last picture";
  if (painting) sub = "This takes about a minute";
  else if (state.frame_session.active) sub = "On your Frame";
  else if (state.status.tv_clients_connected) sub = "On the browser display";
  $("miniSub").textContent = sub;
  if (changed("mini", image.id)) {
    $("miniImg").src = fileUrl(image, "thumb");
    $("miniGlow").src = fileUrl(image, "thumb");
  }
}

function renderPictures() {
  const withImages = [...new Map(state.images.map((im) => [im.book_id, im.book_title]))];
  if (!["all", "favourites"].includes(filter) && !withImages.some(([id]) => id === filter)) filter = "all";
  if (changed("chips", withImages, filter)) {
    const chips = [["all", "All"], ["favourites", "Favourites"], ...withImages];
    $("chips").innerHTML = chips
      .map(([id, label]) => `<button class="pill" type="button" data-filter="${esc(id)}" aria-pressed="${id === filter}">${esc(label)}</button>`)
      .join("");
  }
  $("chips").hidden = !state.images.length;

  const images = state.images.filter(
    (im) => filter === "all" || (filter === "favourites" ? im.favorite : im.book_id === filter),
  );
  const displayed = state.images.find(isDisplayed)?.id;
  if (changed("grid", displayed, images.map((im) => [im.id, im.favorite]))) {
    $("grid").innerHTML = images
      .map((im) => `
        <button type="button" data-image="${esc(im.id)}" aria-label="${esc(`${im.scene_title}, ${im.book_title}${im.id === displayed ? ", on display" : ""}`)}">
          <img src="${fileUrl(im, "thumb")}" alt="" loading="lazy" />
          ${im.id === displayed ? '<span class="badge">On display</span>' : ""}
          ${im.favorite ? '<svg><use href="#i-heart" /></svg>' : ""}
        </button>`)
      .join("");
  }
  $("gridEmpty").hidden = images.length > 0;
  $("gridEmpty").innerHTML = state.images.length
    ? "No favourites yet. Tap the heart on a picture to keep it here."
    : 'Nothing painted yet. Switch on a book, then turn on painting when you sit down to read.<br /><a class="pill solid" href="#books">Choose a book</a>';
}

function renderBooks() {
  $("syncText").textContent = state.status.last_sync_at
    ? `Synced with Readwise ${ago(state.status.last_sync_at)}. Tap a book to change its style.`
    : "Switch on the books you want pictures for.";
  $("bookSearch").hidden = state.books.length <= 8;
  const query = $("bookSearch").value.trim().toLowerCase();
  const books = state.books.filter((b) => `${b.title} ${b.author}`.toLowerCase().includes(query));
  const latest = new Map();
  state.images.forEach((im) => { if (!latest.has(im.book_id)) latest.set(im.book_id, im); });

  const rows = books.map((b) => [b.doc_id, b.title, b.author, b.enabled, b.style, pct(b.reading_progress), latest.get(b.doc_id)?.id]);
  if (!changed("books", query, state.status.readwise_configured, rows)) return;
  const row = (b) => {
    const art = latest.get(b.doc_id);
    const read = b.reading_progress > 0 ? `${pct(b.reading_progress)} read` : "Not started";
    return `
      <div class="book">
        <button class="book-open" type="button" data-book="${esc(b.doc_id)}">
          ${art ? `<img src="${fileUrl(art, "thumb")}" alt="" loading="lazy" />` : '<span class="noart"><svg><use href="#i-book" /></svg></span>'}
          <span><b>${esc(b.title)}</b><small>${esc(b.author)}</small><small>${read}${b.enabled ? `, ${esc(styleName(b.style).toLowerCase())}` : ""}</small></span>
        </button>
        <input type="checkbox" role="switch" class="switch" data-toggle="${esc(b.doc_id)}" aria-label="Paint ${esc(b.title)}" ${b.enabled ? "checked" : ""} />
      </div>`;
  };
  const group = (title, list) => (list.length ? `<h2 class="group">${title}</h2>${list.map(row).join("")}` : "");
  let html = group("Painted while you read", books.filter((b) => b.enabled)) + group("Other books", books.filter((b) => !b.enabled));
  if (!html) {
    html = `<p class="empty">${
      query ? "No book matches your search."
      : state.status.readwise_configured ? "No EPUBs found in Readwise. Add one there, then tap Sync."
      : "Readwise isn’t connected. Add READWISE_TOKEN to your server’s .env file and restart."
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
    ? `Unsaved changes. Last confirmed daily limit: ${state.settings.daily_limit}.`
    : "Unsaved changes.";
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
  const rows = [
    ["The Frame", s.frame_configured ? display : "Not set up"],
    ["Browser displays open", s.tv_clients_connected],
    ["Readwise", s.readwise_configured ? (s.last_sync_at ? `Synced ${ago(s.last_sync_at)}` : "Not synced yet") : "Not set up"],
    ["Gemini", s.gemini_configured ? "Ready" : "Not set up"],
    ["Pictures today", `${state.generations_today} of ${state.settings.daily_limit}`],
    ["Database backup", s.backup?.at ? `${s.backup.failed ? "Failed" : "Verified"} ${ago(s.backup.at)}` : "Pending"],
  ];
  if (changed("connections", rows)) {
    $("connections").innerHTML = rows.map(([k, v]) => `<div class="row"><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("");
  }
}

function renderPaintSheet() {
  const book = bookOf(paintBookId);
  if (!book) return;
  const { generations_today: used, settings, status } = state;
  $("paintTitle").textContent = `New picture for ${book.title}`;
  $("paintLead").textContent = book.reading_progress > 0
    ? `Uses only what you’ve read, up to ${pct(book.reading_progress)}. The style also applies to automatic pictures.`
    : "Start reading first. There’s nothing to paint at 0%.";
  if (changed("styles", book.doc_id, book.style)) {
    const focused = $("styleTiles").contains(document.activeElement);
    $("styleTiles").innerHTML = STYLES.map(([value, label]) => {
      const on = value === book.style;
      return `<button type="button" role="radio" class="style ${value === "auto" ? "wide" : ""}" data-style="${value}" aria-checked="${on}" tabindex="${on ? 0 : -1}">
        ${value === "auto" ? "" : `<img src="/static/styles/${value}.jpg" alt="" />`}<span>${label}</span></button>`;
    }).join("");
    if (focused) $("styleTiles").querySelector('[aria-checked="true"]')?.focus();
  }
  $("paintEnabled").checked = book.enabled;

  const limit = used >= settings.daily_limit;
  $("paintQuota").textContent = !status.gemini_configured
    ? "Gemini isn’t connected. Add GEMINI_API_KEY to your server’s .env file and restart."
    : limit ? `All ${settings.daily_limit} pictures for today are used. You can raise the limit in Settings.`
    : `${used} of ${settings.daily_limit} pictures used today`;
  const go = $("paintGo");
  go.disabled = limit || !status.gemini_configured || !book.reading_progress || Boolean(status.generating_book_id);
  go.querySelector("span").textContent = status.generating_book_id
    ? "Painting"
    : book.style === "auto" ? "Paint" : `Paint in ${styleName(book.style).toLowerCase()}`;
}

/* ---------- Navigation ---------- */

function currentRoute() {
  const hash = location.hash.slice(1);
  if (hash === "now" || PAGES.includes(hash)) return hash;
  return "now";
}

function route() {
  const name = currentRoute();
  const page = name === "now" ? document.body.dataset.page || "pictures" : name;
  const pageChanged = document.body.dataset.page !== page;
  document.body.dataset.route = name;
  document.body.dataset.page = page;
  PAGES.forEach((p) => { $(`page-${p}`).hidden = p !== page; });
  document.querySelectorAll("[data-tab]").forEach((el) => {
    if (el.dataset.tab === page) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  document.querySelector(".player-top .close").href = `#${page}`;
  $("browse").inert = name === "now" && !desktop.matches;
  $("player").inert = name !== "now" && !desktop.matches;
  if (pageChanged) window.scrollTo(0, 0);
  if (state) renderPlayer();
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
  apply(await api(`/api/books/${encodeURIComponent(id)}`, "PATCH", body));
}

async function paint(bookId) {
  $("paintSheet").close();
  requestSeq += 1;
  state.status.generating_book_id = bookId;
  viewId = null;
  render();
  schedulePoll();
  try {
    const result = await api(`/api/books/${encodeURIComponent(bookId)}/generate`, "POST", { sync_first: true });
    viewId = null;
    apply(result.state);
    toast(`Painted “${result.image.scene_title}”`);
  } catch (error) {
    // A phone that slept loses the request, but the server keeps painting; polling picks it up.
    if (!(error instanceof TypeError)) toast(error.message);
    await refresh();
  }
  schedulePoll();
}

document.addEventListener("click", (event) => {
  const el = event.target.closest("[data-paint], [data-filter], [data-image], [data-book], [data-style]");
  if (!el || !state) return;
  if ("paint" in el.dataset) {
    const image = el.closest("#mini") ? activeImage() : viewedImage();
    if (image) openPaintSheet(image.book_id);
  } else if (el.dataset.filter) {
    filter = el.dataset.filter;
    renderPictures();
    document.querySelector('.chips [aria-pressed="true"]')?.focus({ preventScroll: true });
  } else if (el.dataset.image) {
    viewId = el.dataset.image;
    if (desktop.matches) renderPlayer();
    else location.hash = "now";
  } else if (el.dataset.book) {
    openPaintSheet(el.dataset.book);
  } else if (el.dataset.style) {
    act(null, () => patchBook(paintBookId, { style: el.dataset.style }));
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
      toast(raw === "" ? "Enter a number" : `Enter a number from ${el.min} to ${el.max}`);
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
    toast("Saved");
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
$("miniOpen").addEventListener("click", () => { viewId = null; });
$("bookSearch").addEventListener("input", () => state && renderBooks());

$("favBtn").addEventListener("click", () => {
  const image = viewedImage();
  act($("favBtn"), async () =>
    apply(await api(`/api/images/${encodeURIComponent(image.id)}/favorite`, "PATCH", { favorite: !image.favorite })));
});

$("showBtn").addEventListener("click", () => {
  const image = viewedImage();
  act($("showBtn"), async () => {
    const result = await api(`/api/images/${encodeURIComponent(image.id)}/show`, "POST");
    viewId = image.id;
    apply(result.state);
    const s = state.status;
    if (!s.frame_configured) toast("Shown on the browser display");
    else if (!s.frame_reachable) toast("The Frame isn’t reachable, so the picture wasn’t sent");
    else if (!s.frame_art_mode_on) toast("Switch the Frame to Art Mode, then show the picture again");
    else toast("Shown on your Frame");
  });
});

$("restoreBtn").addEventListener("click", () => act($("restoreBtn"), async () => {
  apply(await api("/api/frame/session/end", "POST"));
  toast(state.status.frame_reachable && state.status.frame_art_mode_on
    ? "Your own art is back"
    : "Reading session ended. The Frame wasn’t in Art Mode, so its picture didn’t change");
}));

async function setPainting(on) {
  apply(await api("/api/settings", "PATCH", { paused: !on }));
  toast(on ? "Painting started" : "Painting stopped");
}
$("sessionSwitch").addEventListener("change", () =>
  act($("sessionSwitch"), () => setPainting($("sessionSwitch").checked)));

$("retryBtn").addEventListener("click", () => act($("retryBtn"), refresh));

$("syncBtn").addEventListener("click", () => act($("syncBtn"), async () => {
  apply(await api("/api/sync", "POST"));
  toast("Synced with Readwise");
}));

$("moreBtn").addEventListener("click", () => {
  const image = viewedImage();
  deleteArmed = false;
  $("moreTitle").textContent = image.scene_title;
  $("moreLead").textContent = `${styleName(image.style)}, painted at ${pct(image.progress)} of ${image.book_title} on ${when(image.created_at)}.`;
  $("deleteBtn").dataset.id = image.id;
  $("deleteBtn").querySelector("span").textContent = "Delete picture";
  $("moreSheet").showModal();
});

$("deleteBtn").addEventListener("click", () => {
  if (!deleteArmed) {
    deleteArmed = true;
    $("deleteBtn").querySelector("span").textContent = "Tap again to delete it for good";
    return;
  }
  $("moreSheet").close();
  act($("deleteBtn"), async () => {
    const { id } = $("deleteBtn").dataset;
    const onFrame = state.frame_session.active && id === state.settings.active_image_id;
    const next = await api(`/api/images/${encodeURIComponent(id)}`, "DELETE");
    viewId = null;
    apply(next);
    toast("Picture deleted");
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
  const policy = account.protected ? "Shared token access remains available."
    : "Open access. An account is optional and does not lock the app.";
  $("accessNote").textContent = account.username
    ? `Signed in as ${account.username}. Sign in again after 90 days without use. ${policy}` : policy;
  $("accountAction").hidden = false;
  $("accountAction").textContent = account.username ? "Change password" : account.configured ? "Sign in" : "Set up account";
  $("logout").hidden = !account.username;
  if ($("manageKeys")) $("manageKeys").hidden = !account.username;
}

async function keyAction(work) {
  $("keyError").textContent = "";
  $("createKey").disabled = $("closeKeys").disabled = $("keyList").inert = true;
  try {
    await work();
  } catch (error) {
    $("keyError").textContent = error.message;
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
    used.textContent = key.last_used ? "Last used " + new Date(key.last_used).toLocaleString() : "Never used";
    name.append(used);
    const revoke = document.createElement("button");
    revoke.type = "button";
    revoke.textContent = "Revoke";
    revoke.onclick = () => {
      if (confirm(`Revoke the key for ${key.name}?`)) keyAction(async () => {
        await accountRequest("/keys/" + key.id, {}, "DELETE");
        row.remove();
        toast("Key revoked");
      });
    };
    row.append(name, revoke);
    $("keyList").append(row);
  }
}

// The v3 worker may have served the previous HTML while updating this script.
if ($("manageKeys")) {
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
    $("keyForm").reset();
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
}

function accessFields(mode) {
  accessMode = mode;
  const token = mode === "token";
  const setup = mode === "setup";
  $("accessError").textContent = "";
  $("accessTitle").textContent = $("accessSubmit").textContent = token ? "Unlock" : setup ? "Set up account" : "Sign in";
  $("accessLead").textContent = token ? "Use READFRAME_API_TOKEN from your server. This device remembers it."
    : setup ? "Read setup-code in your server’s data folder. Choose a password of at least 12 characters."
    : "Use your ReadFrame account. This device stays signed in for 90 days after your last visit.";
  for (const [id, show] of Object.entries({ setupCode: setup, username: !token, password: !token, tokenInput: token })) {
    $(id).disabled = $(id).parentElement.hidden = !show;
  }
  $("password").autocomplete = setup ? "new-password" : "current-password";
  $("password").minLength = setup ? 12 : 1;
  $("switchAccess").hidden = !account.protected;
  $("switchAccess").textContent = token ? (account.configured ? "Sign in with password" : "Set up account") : "Use access token";
}

function lock() {
  if ($("locked").open) return;
  $("keySheet")?.close();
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
    $("accessError").textContent = error.message;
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
    toast("Password changed");
  } catch (error) {
    if (error.status === 401) {
      if (account.protected) lock();
      await unlock("login");
    }
    $("changeError").textContent = error.status === 401 ? "Check your entries and save again." : error.message;
  } finally {
    button.disabled = false;
  }
};

// Tapping the dimmed area around a sheet closes it.
document.querySelectorAll("#paintSheet, #moreSheet").forEach((sheet) => {
  sheet.addEventListener("click", (event) => { if (event.target === sheet) sheet.close(); });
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
if (location.search) history.replaceState(null, "", "/");

async function runLaunchAction() {
  if (document.prerendering || document.hidden) return;
  const action = launchAction;
  if (!["start", "stop"].includes(action) || (!state && !offline)) return; // Token still missing.
  launchAction = null;
  if (offline) toast(`Can’t reach ReadFrame, so painting didn’t ${action}`);
  else await act(null, () => setPainting(action === "start"));
}

document.addEventListener("prerenderingchange", runLaunchAction);
window.addEventListener("hashchange", route);
window.addEventListener("resize", () => state && renderPlayer());
desktop.addEventListener("change", route);
document.addEventListener("visibilitychange", async () => {
  if (!document.hidden) {
    await refresh();
    await runLaunchAction();
  }
  schedulePoll();
});

route();
// The retry link follows the blocking script so it won't flash during download.
document.addEventListener("DOMContentLoaded", () => $("startup")?.remove());
$("browse").hidden = $("player").hidden = false;
updateAccount().catch(() => {}).then(refresh).then(runLaunchAction).then(schedulePoll);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
