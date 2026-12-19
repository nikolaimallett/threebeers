/* Service worker (design.md §6): precache the app shell, serve navigations
   stale-while-revalidate, fall back to offline.html when offline and uncached.
   Bump VERSION whenever the shell changes; activate moves the visited pages
   into the new cache before purging older ones. */

const VERSION = "27";
const SHELL = `shell-${VERSION}`;
const OFFLINE_PAGE = "/static/offline.html";

// The app shell (design.md §6): the static assets, the manifest, the icons,
// the offline.html fallback — and the offline stack itself, so the catalog,
// the outbox, and the vendored SQLite-WASM build are all on hand the moment
// the connection drops. The catalog worker and the nested OPFS proxy worker
// are listed at the exact URLs they are fetched at: cache keys carry the
// query string, and these are the queries the runtime appends — catalog.js
// spawns the worker with ?sqlite3.dir= (the build's mechanism for locating
// the proxy worker inside it), and the build spawns the proxy with
// ?vfs=opfs.
const PRECACHE = [
  "/manifest.webmanifest",
  "/static/css/app.css",
  "/static/js/picker.js",
  "/static/js/checkin_picker.js",
  "/static/js/venue_picker.js",
  "/static/js/rating_slider.js",
  "/static/js/producer_picker.js",
  "/static/js/tag_picker.js",
  "/static/js/pwa.js",
  "/static/js/offline/idb.js",
  "/static/js/offline/catalog.js",
  "/static/js/offline/catalog.worker.js?sqlite3.dir=/static/vendor/sqlite/",
  "/static/js/offline/offline_sync.js",
  "/static/js/offline/offline_forms.js",
  "/static/js/offline/outbox.js",
  "/static/vendor/htmx.min.js",
  "/static/vendor/sqlite/sqlite3.js",
  "/static/vendor/sqlite/sqlite3.wasm",
  "/static/vendor/sqlite/sqlite3-opfs-async-proxy.js?vfs=opfs",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/offline.html",
];

// True when a cached request is one of the precache entries. The precache
// holds two URLs that carry a query string (the catalog worker and the
// nested OPFS proxy), and cache keys carry the query — so the comparison has
// to include it, not just the pathname, or those entries read as visited
// pages and get dropped on a write.
const PRECACHE_URLS = new Set(PRECACHE);

function isPrecached(request) {
  const url = new URL(request.url);
  return PRECACHE_URLS.has(url.pathname + url.search);
}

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
        Promise.all(
          keys
            .filter((key) => key !== SHELL)
            .map((key) =>
              migratePages(key).then(
                () => caches.delete(key),
                // A cache that cannot be read stays for the next attempt
                // rather than being deleted with its pages.
                () => undefined
              )
            )
        )
      )
      .then(() => self.clients.claim())
      .then(cacheOpenPages)
      .catch(() => {
        // Offline at activation: nothing to fetch; keep going.
      })
  );
});

// A version bump must not empty the page cache: "recently visited pages open
// offline" (design.md §6) has to survive updates. The precache is versioned;
// the visited pages move into the new cache before the old one is deleted.
// Entries the new precache already holds are left behind — they are freshly
// installed — so only visited pages cross over.
function migratePages(oldKey) {
  return caches.open(oldKey).then((oldCache) =>
    oldCache.keys().then((requests) =>
      caches.open(SHELL).then((newCache) =>
        Promise.all(
          requests
            .filter((request) => !isPrecached(request))
            .map((request) =>
              oldCache.match(request).then((response) => {
                if (response) {
                  return newCache.put(request, response);
                }
              })
            )
        )
      )
    )
  );
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);

  // The JSON API is never touched (design.md §6): the offline stack owns it.
  if (url.pathname.startsWith("/api/")) {
    return;
  }
  // A form submission is a write: the page it lands on must be the post-write
  // one, so handleWrite clears the cached navigations once it succeeds.
  if (request.method !== "GET") {
    event.respondWith(handleWrite(request));
    return;
  }
  // Auth pages are never cached (design.md §6).
  if (url.pathname === "/login" || url.pathname === "/signup") {
    return;
  }

  if (request.mode === "navigate") {
    event.respondWith(navigation(plain(request)));
  } else if (url.pathname.startsWith("/static/")) {
    event.respondWith(staleWhileRevalidate(plain(request)));
  }
});

// A form submission: the write may change any page. Once it succeeds and
// redirects, clear the cached navigations before the response goes back, so
// the page the browser lands on is fetched fresh — not the pre-write copy the
// cache would otherwise serve. A submission that fails validation re-renders
// its form and leaves the cache untouched.
function handleWrite(request) {
  return fetch(request).then(async (response) => {
    if (!response.redirected) {
      return response;
    }
    try {
      await invalidatePages();
    } catch (e) {
      // The write succeeded; a cache we cannot clear must not fail it.
    }
    return Response.redirect(response.url, 303);
  });
}

// Drop the cached navigations — everything the precache does not hold — so a
// write is never masked by a cached page. The precache (the offline stack)
// stays.
function invalidatePages() {
  return caches.open(SHELL).then((cache) =>
    cache.keys().then((requests) =>
      Promise.all(
        requests
          .filter((request) => !isPrecached(request))
          .map((request) => cache.delete(request))
      )
    )
  );
}

// The FetchEvent's request carries mode "navigate", which the fetch/Cache
// APIs handle differently than the plain requests we write the cache with.
// A normalized Request from the same URL keys identically (mode is not part
// of the cache key) and writes reliably.
function plain(request) {
  return new Request(request.url, { method: request.method });
}

// Serve the cached page if we have one and refresh in the background; on a
// cold miss, fetch and store the fresh response so the next visit — or an
// offline visit — has it. Fetch failures fall back to offline.html.
function navigation(request) {
  return caches.match(request).then((cached) => {
    if (cached) {
      revalidate(request);
      return cached;
    }
    return fetch(request)
      .then((response) => {
        store(request, response);
        if (response.redirected) {
          // The fetch followed a redirect (e.g. a login bounce). Returning
          // the followed response fails the navigation; issue the redirect
          // ourselves so the browser processes it natively.
          return Response.redirect(response.url, 303);
        }
        return response;
      })
      .catch(() => caches.match(OFFLINE_PAGE));
  });
}

function staleWhileRevalidate(request) {
  return caches.match(request).then((cached) => {
    if (cached) {
      revalidate(request);
      return cached;
    }
    return fetch(request).then(
      (response) => {
        store(request, response);
        return response;
      },
      // Offline with nothing cached: the resource simply is not there.
      // Answer with a failure rather than an unhandled rejection.
      () => new Response(null, { status: 504 })
    );
  });
}

// Store a fresh response unless it is an error or a login bounce: the page
// is stale or the session is gone, and a cached copy would outlive it.
function store(request, response) {
  if (!response.ok || response.redirected) {
    return;
  }
  // Clone synchronously: the caller hands the original back to the page
  // immediately, and cloning an already-used body throws.
  const copy = response.clone();
  caches.open(SHELL).then((cache) => cache.put(request, copy));
}

// Refresh the cached copy in the background. An error or a login bounce means
// the cached copy is stale or the session is gone: drop it, so a logged-out
// browser stops serving the previous session's pages (design.md §6).
function revalidate(request) {
  fetch(request)
    .then((response) => {
      if (!response.ok || response.redirected) {
        return caches.open(SHELL).then((cache) => cache.delete(request));
      }
      return store(request, response);
    })
    .catch(() => {
      // Offline right now: keep the cached copy.
    });
}

// A version that activates takes over tabs opened before it existed: nothing
// has cached those pages yet. Fetch and store them now so "recently visited
// pages open offline" holds from the first takeover. Auth pages stay uncached
// (design.md §6).
function cacheOpenPages() {
  return self.clients.matchAll().then((clients) =>
    Promise.all(
      clients
        .filter((client) => {
          const { pathname } = new URL(client.url);
          return pathname !== "/login" && pathname !== "/signup";
        })
        .map((client) => {
          const request = new Request(client.url);
          return fetch(request).then((response) => store(request, response));
        })
    )
  );
}