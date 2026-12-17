/* catalog.worker.js — the offline catalog's SQLite engine (design.md §6).

   The OPFS sqlite3_vfs refuses to install on the main thread — it requires a
   worker context — so the SQLite-WASM database lives in this worker and the
   main thread's catalog.js talks to it over postMessage. This file owns the
   database: opening it, applying snapshots and deltas, answering searches,
   and upserting offline-created rows.

   Handle discipline (unchanged from the main-thread design): the refresh
   operations (usable, applyChanges) run on short-lived handles and the
   snapshot import writes the file directly, while the single long-lived
   working handle (open) is opened afterwards — two handles are never open on
   the same OPFS file at once, and the working handle always sees the current
   file.

   The snapshot only ever holds live rows, so its drinks/producers tables have
   no active/merged columns and local search never filters on them.

   Loaded as a classic worker by catalog.js; it imports the vendored
   SQLite-WASM build, whose OPFS VFS in turn spawns a second, nested worker
   (sqlite3-opfs-async-proxy.js, also vendored) to serve the async OPFS
   handles. catalog.js spawns this worker with ?sqlite3.dir= so the build
   finds that nested worker beside its own copy. */

"use strict";

// The build tries to install two OPFS VFSes, each spawning its own nested
// worker; this catalog uses only "opfs" (sqlite3.oo1.OpfsDb), so the unused
// "opfs-wl" is turned off rather than paid for on every load.
self.sqlite3ApiConfig = {
  disable: {
    vfs: {
      "opfs-wl": true,
    },
  },
};

importScripts("/static/vendor/sqlite/sqlite3.js");

var CATALOG_DB = "/catalog.db";
var VENDOR_DIR = "/static/vendor/sqlite/";
var SEARCH_LIMIT = 100;

var sqlite3 = null; // the SQLite-WASM module
var db = null; // the long-lived working catalog handle
var ftsReady = null; // cached FTS5 availability (null = unknown)

// Bind-key convention: the vendored build resolves oo1 bind keys against the
// SQL token INCLUDING its leading prefix character, so every bind key below is
// written ":name" to match the ":name" placeholder in the SQL. A bare "name"
// key is rejected with "Invalid bind() parameter name".

// --- SQLite-WASM ---------------------------------------------------------

function initSqlite() {
  // locateFile pins the wasm beside the vendor copy. The build is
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

// --- snapshot + delta application ----------------------------------------

function importSnapshot(bytes) {
  // importDb validates the SQLite header, so a corrupt download throws and
  // the previous catalog is left untouched.
  return sqlite3.oo1.OpfsDb.importDb(CATALOG_DB, bytes);
}

// Apply a /api/changes delta on a short-lived handle, through the same
// upserts offline creation uses — one implementation of the row + FTS
// bookkeeping. Producers land before drinks so a drink's FTS row can pick up
// its producer name. FTS bookkeeping is skipped when the snapshot shipped
// without FTS tables. Upserts are idempotent, so a delta that fails partway
// is simply re-applied on the next refresh (the stored watermark only
// advances on success).
function applyChanges(delta) {
  withCatalog(function (handle) {
    var hasFts = catalogHasFts(handle);
    (delta.producers || []).forEach(function (producer) {
      upsertProducer(handle, producer, hasFts);
    });
    (delta.drinks || []).forEach(function (drink) {
      upsertDrink(handle, drink, hasFts);
    });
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
    var bind = { ":pattern": "%" + escapeLike(query.trim()) + "%" };
    if (category) {
      bind[":category"] = category;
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
      bind: category
        ? { ":match": match, ":category": category }
        : { ":match": match },
      rowMode: "object",
    }) || []
  );
}

// Producer search for the drink form's picker (flows.md: create drink): the
// same engines over producers_fts — prefix-token FTS, LIKE fallback. The
// snapshot's producers table carries id, name, kind, location; the picker
// shows name and kind.
function searchProducers(query) {
  if (!db || !query || !query.trim()) {
    return [];
  }
  var match = ftsMatch(query);
  if (!match || !ftsAvailable()) {
    return (
      db.exec({
        sql: "SELECT id, name, kind FROM producers" +
             " WHERE name LIKE :pattern ESCAPE '\\' " +
             "ORDER BY name LIMIT " + SEARCH_LIMIT,
        bind: { ":pattern": "%" + escapeLike(query.trim()) + "%" },
        rowMode: "object",
      }) || []
    );
  }
  return (
    db.exec({
      sql: "SELECT p.id, p.name, p.kind FROM producers_fts" +
           " JOIN producers p ON p.id = producers_fts.producer_id" +
           " WHERE producers_fts MATCH :match " +
           "ORDER BY bm25(producers_fts) LIMIT " + SEARCH_LIMIT,
      bind: { ":match": match },
      rowMode: "object",
    }) || []
  );
}

// Tag suggestions for the drink form's tags field (flows.md: create drink):
// a plain case-insensitive substring of the name. Tags carry no FTS index —
// they are few and short, and the field suggests, it does not search.
function searchTags(query) {
  if (!db || !query || !query.trim()) {
    return [];
  }
  return (
    db.exec({
      sql: "SELECT id, name FROM tags" +
           " WHERE name LIKE :pattern ESCAPE '\\' " +
           "ORDER BY name LIMIT " + SEARCH_LIMIT,
      bind: { ":pattern": "%" + escapeLike(query.trim()) + "%" },
      rowMode: "object",
    }) || []
  );
}

// --- offline creation (design.md §6: inserted on creation, synced by id) --

// `hasFts` may be passed in when the caller already probed it (a delta
// applies many rows against one handle); otherwise it is probed per call.
function upsertProducer(handle, producer, hasFts) {
  handle.exec({
    sql: "INSERT OR REPLACE INTO producers (id, name, kind, location)" +
         " VALUES (:id, :name, :kind, :location)",
    bind: {
      ":id": producer.id,
      ":name": producer.name,
      ":kind": producer.kind,
      ":location": producer.location || null,
    },
  });
  if (hasFts === undefined) {
    hasFts = catalogHasFts(handle);
  }
  if (hasFts) {
    handle.exec({
      sql: "DELETE FROM producers_fts WHERE producer_id = :id",
      bind: { ":id": producer.id },
    });
    handle.exec({
      sql: "INSERT INTO producers_fts (producer_id, name)" +
           " VALUES (:id, :name)",
      bind: { ":id": producer.id, ":name": producer.name },
    });
  }
}

// The delta carries a drink's tags as {id, name} objects (design.md §5); an
// offline creation's payload carries bare names the server resolves on flush.
// Only the {id, name} shape can maintain the local drink_tags join, so the
// bare-names shape is left to the delta that follows the flush.
function setDrinkTags(handle, drink) {
  var tags = drink.tags;
  if (!tags || !tags.length) {
    return;
  }
  var first = tags[0];
  if (!first || typeof first !== "object" || !first.id) {
    return;
  }
  tags.forEach(function (tag) {
    handle.exec({
      sql: "INSERT OR REPLACE INTO tags (id, name) VALUES (:id, :name)",
      bind: { ":id": tag.id, ":name": tag.name },
    });
  });
  handle.exec({
    sql: "DELETE FROM drink_tags WHERE drink_id = :id",
    bind: { ":id": drink.id },
  });
  tags.forEach(function (tag) {
    handle.exec({
      sql: "INSERT OR IGNORE INTO drink_tags (drink_id, tag_id)" +
           " VALUES (:drink_id, :tag_id)",
      bind: { ":drink_id": drink.id, ":tag_id": tag.id },
    });
  });
}

function upsertDrink(handle, drink, hasFts) {
  handle.exec({
    sql: "INSERT OR REPLACE INTO drinks (id, name, producer_id, category," +
         " style, abv, vintage) VALUES (:id, :name, :producer_id, :category," +
         " :style, :abv, :vintage)",
    bind: {
      ":id": drink.id,
      ":name": drink.name,
      ":producer_id": drink.producer_id,
      ":category": drink.category,
      ":style": drink.style || null,
      ":abv": drink.abv,
      ":vintage": drink.vintage,
    },
  });
  setDrinkTags(handle, drink);
  if (hasFts === undefined) {
    hasFts = catalogHasFts(handle);
  }
  if (hasFts) {
    handle.exec({
      sql: "DELETE FROM drinks_fts WHERE drink_id = :id",
      bind: { ":id": drink.id },
    });
    handle.exec({
      sql: "INSERT INTO drinks_fts (drink_id, name, producer_name, style)" +
           " VALUES (:id, :name," +
           " (SELECT name FROM producers WHERE id = :producer_id), :style)",
      bind: {
        ":id": drink.id,
        ":name": drink.name,
        ":producer_id": drink.producer_id,
        ":style": drink.style || null,
      },
    });
  }
}

// --- message handling ------------------------------------------------------

self.addEventListener("message", function (event) {
  var msg = event.data;
  function reply(result) {
    result.reqId = msg.reqId;
    self.postMessage(result);
  }
  try {
    if (msg.type === "usable") {
      // A question, not a command: the answer is data, so it must not use the
      // `ok` field the plumbing reads as a failure flag (that would reject a
      // perfectly good "no, the catalog is empty" and skip the first download).
      reply({ usable: localCatalogIsUsable() });
    } else if (msg.type === "importSnapshot") {
      importSnapshot(msg.bytes).then(
        function () {
          reply({ ok: true });
        },
        function (e) {
          reply({ ok: false, error: String(e) });
        }
      );
    } else if (msg.type === "applyChanges") {
      applyChanges(msg.delta);
      reply({ ok: true });
    } else if (msg.type === "open") {
      db = openCatalog();
      reply({ ok: true });
    } else if (msg.type === "search") {
      reply({ rows: searchDrinks(msg.query, msg.category) });
    } else if (msg.type === "searchProducers") {
      reply({ rows: searchProducers(msg.query) });
    } else if (msg.type === "searchTags") {
      reply({ rows: searchTags(msg.query) });
    } else if (msg.type === "insertDrink") {
      upsertDrink(db, msg.drink);
      reply({ ok: true });
    } else if (msg.type === "insertProducer") {
      upsertProducer(db, msg.producer);
      reply({ ok: true });
    } else {
      reply({ ok: false, error: "unknown message type: " + msg.type });
    }
  } catch (e) {
    reply({ ok: false, error: String(e) });
  }
});

initSqlite().then(
  function () {
    self.postMessage({ type: "loaded" });
  },
  function (e) {
    self.postMessage({ type: "error", error: String(e) });
  }
);