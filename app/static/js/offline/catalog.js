/* catalog.js — the offline catalog (design.md §6): a SQLite-WASM database in
   OPFS holding the drink catalog, refreshed from the server's snapshot and
   deltas, and searched locally with FTS5 (a plain substring LIKE fallback
   when FTS is unavailable).

   The snapshot only ever holds live rows, so its drinks/producers tables have
   no active/merged columns and local search never filters on them.

   Handle discipline: the refresh runs entirely on short-lived handles (a
   probe, a delta applier, the snapshot import), and the single long-lived
   working handle opens afterwards — so two handles are never open on the same
   OPFS file at once, and the working handle always sees the current file.

   Loaded as a classic script after sqlite3.js and idb.js; it installs
   `window.catalog`. */

(function () {
  "use strict";

  var CATALOG_DB = "/catalog.db";
  var VENDOR_DIR = "/static/vendor/sqlite/";
  var META_ID = "snapshot";
  var SEARCH_LIMIT = 100;

  var sqlite3 = null; // the SQLite-WASM module
  var idbDb = null; // IndexedDB handle (meta + outbox stores)
  var db = null; // the long-lived working catalog handle
  var ftsReady = null; // cached FTS5 availability (null = unknown)
  var initPromise = null;

  // --- persistence (design.md §6: protect the offline data from eviction) ---

  function requestPersistence() {
    if (navigator.storage && navigator.storage.persist) {
      navigator.storage.persist();
    }
  }

  // --- SQLite-WASM ---------------------------------------------------------

  function initSqlite() {
    // locateFile pins the wasm beside this script's vendor copy. The build is
    // single-threaded, but its OPFS VFS still needs the page to be
    // cross-origin isolated (the server sends COOP/COEP for exactly this).
    return sqlite3InitModule({
      locateFile: function (path) {
        return VENDOR_DIR + path;
      },
    }).then(function (module) {
      sqlite3 = module;
    });
  }

  function openCatalog() {
    return new sqlite3.oo1.OpfsDb(CATALOG_DB);
  }

  // Run fn against a freshly opened catalog handle, then close it. Used for
  // the one-shot operations during refresh; the working handle opens later.
  function withCatalog(fn) {
    var handle = openCatalog();
    try {
      var result = fn(handle);
      handle.close();
      return result;
    } catch (e) {
      try {
        handle.close();
      } catch (closeError) {
        /* the handle was already gone */
      }
      throw e;
    }
  }

  function catalogHasFts(handle) {
    try {
      handle.exec({ sql: "SELECT 1 FROM drinks_fts LIMIT 0" });
      return true;
    } catch (e) {
      return false;
    }
  }

  // True when the local catalog file exists and answers a basic query. A
  // missing file opens as an empty database (no tables), and a corrupt one
  // throws here — both mean "re-download the full snapshot".
  function localCatalogIsUsable() {
    try {
      return withCatalog(function (handle) {
        handle.exec({ sql: "SELECT count(*) FROM drinks", rowMode: "array" });
        return true;
      });
    } catch (e) {
      return false;
    }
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

  function importSnapshot(bytes) {
    // importDb validates the SQLite header, so a corrupt download throws and
    // the previous catalog is left untouched.
    return sqlite3.oo1.OpfsDb.importDb(CATALOG_DB, bytes);
  }

  function downloadFullSnapshot() {
    return fetchSnapshot(null).then(function (response) {
      if (!response.ok) {
        return;
      }
      return response.arrayBuffer().then(function (bytes) {
        return importSnapshot(bytes).then(function () {
          return saveMetaFromResponse(response);
        });
      });
    });
  }

  // Apply a /api/changes delta on a short-lived handle. Producers land before
  // drinks so a drink's FTS row can pick up its producer name. FTS
  // bookkeeping is skipped when the snapshot shipped without FTS tables.
  // Upserts are idempotent, so a delta that fails partway is simply
  // re-applied on the next refresh (the stored watermark only advances on
  // success).
  function applyChanges(delta) {
    withCatalog(function (handle) {
      var hasFts = catalogHasFts(handle);
      (delta.producers || []).forEach(function (producer) {
        handle.exec({
          sql: "INSERT OR REPLACE INTO producers (id, name, kind, location)" +
               " VALUES (:id, :name, :kind, :location)",
          bind: {
            id: producer.id,
            name: producer.name,
            kind: producer.kind,
            location: producer.location,
          },
        });
        if (hasFts) {
          handle.exec({
            sql: "DELETE FROM producers_fts WHERE producer_id = :id",
            bind: { id: producer.id },
          });
          handle.exec({
            sql: "INSERT INTO producers_fts (producer_id, name)" +
                 " VALUES (:id, :name)",
            bind: { id: producer.id, name: producer.name },
          });
        }
      });
      (delta.drinks || []).forEach(function (drink) {
        handle.exec({
          sql: "INSERT OR REPLACE INTO drinks (id, name, producer_id, category," +
               " style, abv, vintage) VALUES (:id, :name, :producer_id, :category," +
               " :style, :abv, :vintage)",
          bind: {
            id: drink.id,
            name: drink.name,
            producer_id: drink.producer_id,
            category: drink.category,
            style: drink.style,
            abv: drink.abv,
            vintage: drink.vintage,
          },
        });
        if (hasFts) {
          handle.exec({
            sql: "DELETE FROM drinks_fts WHERE drink_id = :id",
            bind: { id: drink.id },
          });
          handle.exec({
            sql: "INSERT INTO drinks_fts (drink_id, name, producer_name, style)" +
                 " VALUES (:id, :name," +
                 " (SELECT name FROM producers WHERE id = :producer_id), :style)",
            bind: {
              id: drink.id,
              name: drink.name,
              producer_id: drink.producer_id,
              style: drink.style,
            },
          });
        }
      });
    });
  }

  function applyDeltaSince(watermark, etag) {
    return fetch("/api/changes?since=" + encodeURIComponent(watermark))
      .then(function (response) {
        if (!response.ok) {
          return;
        }
        return response.json().then(function (delta) {
          applyChanges(delta);
          return writeMeta(delta.watermark, etag);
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
        if (!meta || !localCatalogIsUsable()) {
          // First run, or the local catalog is missing/corrupt: full download.
          return downloadFullSnapshot();
        }
        return fetchSnapshot(meta.etag).then(function (response) {
          if (response.status === 304) {
            // Current: apply only the rows created since the watermark.
            return applyDeltaSince(meta.watermark, meta.etag);
          }
          if (response.ok) {
            return response.arrayBuffer().then(function (bytes) {
              return importSnapshot(bytes).then(function () {
                return saveMetaFromResponse(response);
              });
            });
          }
          /* any other status: keep the local catalog */
        });
      })
      .catch(function () {
        /* no network (or a failed refresh): the local catalog stands */
      });
  }

  // --- local search ---------------------------------------------------------

  function ftsMatch(query) {
    // Each typed token becomes a quoted prefix query, matching the server's
    // search engine (design.md §5): "mill" finds "Miller Lite".
    var tokens = query
      .split(/\s+/)
      .map(function (token) {
        return token.replace(/["*]/g, "");
      })
      .filter(function (token) {
        return token;
      });
    if (!tokens.length) {
      return null;
    }
    return tokens
      .map(function (token) {
        return '"' + token + '"*';
      })
      .join(" ");
  }

  function escapeLike(value) {
    return value.replace(/[\\%_]/g, function (char) {
      return "\\" + char;
    });
  }

  function ftsAvailable() {
    if (ftsReady !== null) {
      return ftsReady;
    }
    try {
      db.exec({ sql: "SELECT 1 FROM drinks_fts LIMIT 0" });
      ftsReady = true;
    } catch (e) {
      ftsReady = false;
    }
    return ftsReady;
  }

  function searchDrinks(query, category) {
    if (!db || !query || !query.trim()) {
      return [];
    }
    var match = ftsMatch(query);
    if (!match || !ftsAvailable()) {
      // LIKE fallback: a case-insensitive substring of the name. The snapshot
      // carries no normalized column, so this matches raw names.
      var bind = { pattern: "%" + escapeLike(query.trim()) + "%" };
      if (category) {
        bind.category = category;
      }
      return (
        db.exec({
          sql: "SELECT d.id, d.name, p.name AS producer_name, d.category" +
               " FROM drinks d JOIN producers p ON p.id = d.producer_id" +
               " WHERE d.name LIKE :pattern ESCAPE '\\' " +
               (category ? "AND d.category = :category " : "") +
               "ORDER BY d.name LIMIT " + SEARCH_LIMIT,
          bind: bind,
          rowMode: "object",
        }) || []
      );
    }
    return (
      db.exec({
        sql: "SELECT d.id, d.name, p.name AS producer_name, d.category" +
             " FROM drinks_fts JOIN drinks d ON d.id = drinks_fts.drink_id" +
             " JOIN producers p ON p.id = d.producer_id" +
             " WHERE drinks_fts MATCH :match " +
             (category ? "AND d.category = :category " : "") +
             "ORDER BY bm25(drinks_fts) LIMIT " + SEARCH_LIMIT,
        bind: category ? { match: match, category: category } : { match: match },
        rowMode: "object",
      }) || []
    );
  }

  // --- offline creation (design.md §6: inserted on creation, synced by id) --

  function upsertProducer(handle, producer) {
    handle.exec({
      sql: "INSERT OR REPLACE INTO producers (id, name, kind, location)" +
           " VALUES (:id, :name, :kind, :location)",
      bind: {
        id: producer.id,
        name: producer.name,
        kind: producer.kind,
        location: producer.location || null,
      },
    });
    if (catalogHasFts(handle)) {
      handle.exec({
        sql: "DELETE FROM producers_fts WHERE producer_id = :id",
        bind: { id: producer.id },
      });
      handle.exec({
        sql: "INSERT INTO producers_fts (producer_id, name)" +
             " VALUES (:id, :name)",
        bind: { id: producer.id, name: producer.name },
      });
    }
  }

  function upsertDrink(handle, drink) {
    handle.exec({
      sql: "INSERT OR REPLACE INTO drinks (id, name, producer_id, category," +
           " style, abv, vintage) VALUES (:id, :name, :producer_id, :category," +
           " :style, :abv, :vintage)",
      bind: {
        id: drink.id,
        name: drink.name,
        producer_id: drink.producer_id,
        category: drink.category,
        style: drink.style || null,
        abv: drink.abv,
        vintage: drink.vintage,
      },
    });
    if (catalogHasFts(handle)) {
      handle.exec({
        sql: "DELETE FROM drinks_fts WHERE drink_id = :id",
        bind: { id: drink.id },
      });
      handle.exec({
        sql: "INSERT INTO drinks_fts (drink_id, name, producer_name, style)" +
             " VALUES (:id, :name," +
             " (SELECT name FROM producers WHERE id = :producer_id), :style)",
        bind: {
          id: drink.id,
          name: drink.name,
          producer_id: drink.producer_id,
          style: drink.style || null,
        },
      });
    }
  }

  function insertProducer(producer) {
    // Insert on the working handle: creation happens after init, when the
    // refresh handles are closed, so exactly one handle is ever open on the
    // file (the discipline at the top of this file).
    if (!db) {
      throw new Error("the catalog is not ready");
    }
    upsertProducer(db, producer);
  }

  function insertDrink(drink) {
    if (!db) {
      throw new Error("the catalog is not ready");
    }
    upsertDrink(db, drink);
  }

  // --- lifecycle ------------------------------------------------------------

  function init() {
    if (initPromise) {
      return initPromise;
    }
    initPromise = Promise.resolve()
      .then(requestPersistence)
      .then(initSqlite)
      .then(function () {
        return window.idb.open("threebeers-offline", ["meta", "outbox"]);
      })
      .then(function (opened) {
        idbDb = opened;
        return refresh();
      })
      .then(function () {
        // The working handle opens last, so it always sees the current file
        // (a refresh may have replaced it). On an offline first run this is an
        // empty database and search finds nothing until a snapshot arrives.
        db = openCatalog();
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
    searchDrinks: searchDrinks,
    insertDrink: insertDrink,
    insertProducer: insertProducer,
    // The catalog is ready once init() settles and a working handle exists.
    isReady: function () {
      return db !== null;
    },
  };

  // "On app load when online" (design.md §6): initialize as soon as this
  // script is included on a page.
  init();
})();