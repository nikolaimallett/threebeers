/* catalog.js — the offline catalog's main-thread face (design.md §6).

   The SQLite engine lives in catalog.worker.js: the OPFS sqlite3_vfs refuses
   to install on the main thread (it requires a worker context), so this file
   owns the snapshot refresh and the IndexedDB meta, and delegates every
   SQLite operation to the worker over postMessage.

   The catalog's methods answer through the worker, so searchDrinks,
   searchProducers, searchTags, insertDrink, and insertProducer are
   asynchronous; isReady() stays synchronous (the main thread tracks it).

   Loaded as a classic script after idb.js; it installs `window.catalog`. */

(function () {
  "use strict";

  // The worker is spawned with ?sqlite3.dir= so the vendored build locates
  // its nested OPFS proxy worker beside itself (inside a worker the build
  // reads its script directory from this parameter). The precache must hold
  // this exact URL — cache keys carry the query string — see sw.js.
  var WORKER_URL =
    "/static/js/offline/catalog.worker.js?sqlite3.dir=/static/vendor/sqlite/";
  var META_ID = "snapshot";

  var worker = null; // the SQLite engine
  var idbDb = null; // IndexedDB handle (meta + outbox stores)
  var ready = false; // the working handle is open
  var initPromise = null;
  var pending = null; // reqId -> {resolve, reject}
  var reqSeq = 0;
  var loaded = null; // resolves when the worker has SQLite ready

  // --- persistence (design.md §6: protect the offline data from eviction) ---

  function requestPersistence() {
    if (navigator.storage && navigator.storage.persist) {
      navigator.storage.persist();
    }
  }

  // --- worker plumbing ------------------------------------------------------

  function spawnWorker() {
    worker = new Worker(WORKER_URL);
    pending = new Map();
    loaded = new Promise(function (resolve, reject) {
      // A worker script that fails to load never posts a message; fail init
      // rather than wait for a hello that cannot come.
      worker.addEventListener("error", function () {
        reject(new Error("the catalog worker failed to load"));
      });
      worker.addEventListener("message", function (event) {
        var msg = event.data;
        if (msg.type === "loaded") {
          resolve();
          return;
        }
        if (msg.type === "error") {
          reject(new Error(msg.error || "the catalog worker failed"));
          return;
        }
        var entry = pending.get(msg.reqId);
        if (entry) {
          pending.delete(msg.reqId);
          if (msg.ok === false) {
            entry.reject(new Error(msg.error || "the catalog failed"));
          } else {
            entry.resolve(msg);
          }
        }
      });
    });
  }

  // Send one request to the worker and resolve with its reply.
  function request(type, data) {
    return new Promise(function (resolve, reject) {
      var reqId = ++reqSeq;
      pending.set(reqId, { resolve: resolve, reject: reject });
      var msg = Object.assign({ type: type, reqId: reqId }, data);
      worker.postMessage(msg);
    });
  }

  // --- meta (IndexedDB): the snapshot watermark + ETag ---------------------

  function readMeta() {
    return window.idb.get(idbDb, "meta", META_ID);
  }

  function writeMeta(watermark, etag) {
    return window.idb.put(idbDb, "meta", {
      id: META_ID,
      watermark: watermark,
      etag: etag,
    });
  }

  function saveMetaFromResponse(response) {
    var etag = response.headers.get("ETag") || "";
    // The ETag is the quoted watermark; store both forms.
    return writeMeta(etag.replace(/"/g, ""), etag);
  }

  // --- snapshot refresh (design.md §6) -------------------------------------

  function fetchSnapshot(etag) {
    var options = etag ? { headers: { "If-None-Match": etag } } : {};
    return fetch("/api/snapshot", options);
  }

  function downloadFullSnapshot() {
    return fetchSnapshot(null).then(function (response) {
      if (!response.ok) {
        return;
      }
      return response.arrayBuffer().then(function (bytes) {
        return request("importSnapshot", { bytes: bytes }).then(function () {
          return saveMetaFromResponse(response);
        });
      });
    });
  }

  // Apply a /api/changes delta. Producers land before drinks so a drink's FTS
  // row can pick up its producer name; the worker upserts them in that order.
  // Upserts are idempotent, so a delta that fails partway is simply
  // re-applied on the next refresh (the stored watermark only advances on
  // success).
  function applyDeltaSince(watermark, etag) {
    return fetch("/api/changes?since=" + encodeURIComponent(watermark))
      .then(function (response) {
        if (!response.ok) {
          return;
        }
        return response.json().then(function (delta) {
          return request("applyChanges", { delta: delta }).then(function () {
            return writeMeta(delta.watermark, etag);
          });
        });
      })
      .catch(function () {
        /* offline mid-refresh: keep what we have */
      });
  }

  function refresh() {
    if (!navigator.onLine) {
      return Promise.resolve();
    }
    return readMeta()
      .then(function (meta) {
        return request("usable").then(function (msg) {
          if (!meta || !meta.watermark || !msg.usable) {
            // First run, a missing/corrupt local catalog, or an empty-catalog
            // snapshot: full download. The empty watermark cannot feed the
            // delta endpoint (`since` is required), so the first rows after an
            // empty catalog arrive by download, not by delta.
            return downloadFullSnapshot();
          }
          return fetchSnapshot(meta.etag).then(function (response) {
            if (response.status === 304) {
              // Current: apply only the rows created since the watermark.
              return applyDeltaSince(meta.watermark, meta.etag);
            }
            if (response.ok) {
              return response.arrayBuffer().then(function (bytes) {
                return request("importSnapshot", { bytes: bytes }).then(function () {
                  return saveMetaFromResponse(response);
                });
              });
            }
            /* any other status: keep the local catalog */
          });
        });
      })
      .catch(function () {
        /* no network (or a failed refresh): the local catalog stands */
      });
  }

  // --- lifecycle ------------------------------------------------------------

  function init() {
    if (initPromise) {
      return initPromise;
    }
    initPromise = Promise.resolve()
      .then(requestPersistence)
      .then(function () {
        spawnWorker();
        return loaded;
      })
      .then(function () {
        return window.idb.open(window.idb.DB_NAME, window.idb.STORES);
      })
      .then(function (opened) {
        idbDb = opened;
        return refresh();
      })
      .then(function () {
        // The working handle opens last, so it always sees the current file
        // (a refresh may have replaced it). On an offline first run this is an
        // empty database and search finds nothing until a snapshot arrives.
        return request("open");
      })
      .then(function () {
        ready = true;
      })
      .catch(function (e) {
        // A failed init (no OPFS, no network on first run) must not break the
        // page: the catalog simply stays unavailable.
        if (window.console) {
          console.warn("offline catalog unavailable:", e);
        }
      });
    return initPromise;
  }

  window.catalog = {
    init: init,
    // Asynchronous: the answer comes from the worker.
    searchDrinks: function (query, category) {
      return request("search", { query: query, category: category }).then(
        function (msg) {
          return msg.rows || [];
        }
      );
    },
    searchProducers: function (query) {
      return request("searchProducers", { query: query }).then(
        function (msg) {
          return msg.rows || [];
        }
      );
    },
    searchTags: function (query) {
      return request("searchTags", { query: query }).then(
        function (msg) {
          return msg.rows || [];
        }
      );
    },
    insertDrink: function (drink) {
      return request("insertDrink", { drink: drink });
    },
    insertProducer: function (producer) {
      return request("insertProducer", { producer: producer });
    },
    // The catalog is ready once init() settles and the working handle is open.
    isReady: function () {
      return ready;
    },
  };

  // "On app load when online" (design.md §6): initialize as soon as this
  // script is included on a page.
  init();
})();