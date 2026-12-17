/* idb.js — a tiny promise wrapper over IndexedDB (design.md §2). The offline
   app keeps three pieces of client state here: the outbox (queued check-ins,
   deletes, and offline-created drinks/producers), the snapshot meta
   (watermark + ETag), and nothing else. This is deliberately not a general
   IndexedDB library — just the handful of operations those stores need.

   Loaded as a classic script; it installs `window.idb`. */

(function () {
  "use strict";

  // Open (and on first run, create) the database. `stores` are the object
  // store names to ensure exist, each keyed by an "id" field.
  function open(name, stores) {
    return new Promise(function (resolve, reject) {
      var request = indexedDB.open(name, 1);
      request.onupgradeneeded = function () {
        var db = request.result;
        stores.forEach(function (store) {
          if (!db.objectStoreNames.contains(store)) {
            db.createObjectStore(store, { keyPath: "id" });
          }
        });
      };
      request.onsuccess = function () {
        resolve(request.result);
      };
      request.onerror = function () {
        reject(request.error);
      };
    });
  }

  // Run one operation inside a transaction and resolve with its result.
  function run(db, store, mode, operation) {
    return new Promise(function (resolve, reject) {
      var transaction = db.transaction(store, mode);
      var request = operation(transaction.objectStore(store));
      var result;
      request.onsuccess = function () {
        result = request.result;
      };
      transaction.oncomplete = function () {
        resolve(result);
      };
      transaction.onerror = function () {
        reject(transaction.error);
      };
      transaction.onabort = function () {
        reject(transaction.error);
      };
    });
  }

  window.idb = {
    // The one database the offline stack uses and its stores (design.md §6):
    // meta holds the snapshot watermark, outbox the queued records. Both
    // catalog.js and offline_sync.js open them from here, so the names live
    // in one place.
    DB_NAME: "threebeers-offline",
    STORES: ["meta", "outbox"],
    open: open,
    get: function (db, store, key) {
      return run(db, store, "readonly", function (s) {
        return s.get(key);
      });
    },
    getAll: function (db, store) {
      return run(db, store, "readonly", function (s) {
        return s.getAll();
      });
    },
    put: function (db, store, value) {
      return run(db, store, "readwrite", function (s) {
        return s.put(value);
      });
    },
    delete: function (db, store, key) {
      return run(db, store, "readwrite", function (s) {
        return s.delete(key);
      });
    },
  };
})();