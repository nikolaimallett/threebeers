/* Service worker (design.md §6): precache the app shell, serve navigations
   stale-while-revalidate, fall back to offline.html when offline and uncached.
   Bump VERSION whenever the shell changes; activate purges older caches. */

const VERSION = "1";
const SHELL = `shell-${VERSION}`;
const OFFLINE_PAGE = "/static/offline.html";

// The app shell. M3 appends the vendored SQLite-WASM binary here.
const PRECACHE = [
  "/manifest.webmanifest",
  "/static/css/app.css",
  "/static/js/checkin_picker.js",
  "/static/js/pwa.js",
  "/static/vendor/htmx.min.js",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/offline.html",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    Promise.all([
      caches.open(SHELL).then((cache) => cache.addAll(PRECACHE)),
      self.skipWaiting(),
    ])
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== SHELL).map((key) => caches.delete(key)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);

  // Never touch writes or the JSON API (design.md §6).
  if (request.method !== "GET" || url.pathname.startsWith("/api/")) {
    return;
  }
  // Auth pages are never cached (design.md §6).
  if (url.pathname === "/login" || url.pathname === "/signup") {
    return;
  }

  if (request.mode === "navigate") {
    event.respondWith(navigation(request));
  } else if (url.pathname.startsWith("/static/")) {
    event.respondWith(staleWhileRevalidate(request));
  }
});

// Serve the cached page if we have one and refresh in the background; fetch
// fresh otherwise, and fall back to offline.html when there is no network.
function navigation(request) {
  return caches.match(request).then((cached) => {
    if (cached) {
      revalidate(request);
      return cached;
    }
    return fetch(request).catch(() => caches.match(OFFLINE_PAGE));
  });
}

function staleWhileRevalidate(request) {
  return caches.match(request).then((cached) => {
    if (cached) {
      revalidate(request);
      return cached;
    }
    return fetch(request);
  });
}

// Refresh the cached copy in the background. An error or a login bounce means
// the page is stale or the session is gone: drop the cached copy instead of
// storing it, so a logged-out browser stops serving the previous session's
// pages (design.md §6).
function revalidate(request) {
  fetch(request)
    .then((response) => {
      if (!response.ok || response.redirected) {
        return caches.open(SHELL).then((cache) => cache.delete(request));
      }
      return caches.open(SHELL).then((cache) => cache.put(request, response.clone()));
    })
    .catch(() => {
      // Offline right now: keep the cached copy.
    });
}