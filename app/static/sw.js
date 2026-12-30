// Caches the app shell only, so the installed app opens without a connection.
// API calls, artwork and /tv always go to the network.
const CACHE = "readframe-shell-v5";
const SHELL = [
  "/",
  "/manifest.webmanifest",
  "/static/display.css",
  "/static/tokens.css",
  "/static/preferences.js",
  "/static/de.js",
  "/static/app-v5.js",
  "/static/fonts/jetbrains-mono-latin-wght-normal.woff2",
  "/static/fonts/jetbrains-mono-latin-ext-wght-normal.woff2",
  "/static/icons/icon-192.png",
  "/static/icons/favicon.svg",
];
const NETWORK_TIMEOUT_MS = 3000;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL.map((url) => new Request(url, { cache: "reload" }))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((key) => key.startsWith("readframe-shell-") && key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

async function networkFirst(request, path) {
  const cache = await caches.open(CACHE);
  const network = fetch(request).then(async (response) => {
    if (response.ok && !response.redirected) await cache.put(path, response.clone());
    return response;
  });
  const cached = await cache.match(path);
  if (!cached) return network;
  const timeout = new Promise((resolve) => setTimeout(() => resolve(cached), NETWORK_TIMEOUT_MS));
  return Promise.race([network.catch(() => cached), timeout]);
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (!SHELL.includes(url.pathname)) return;
  event.respondWith(networkFirst(event.request, url.pathname));
});
