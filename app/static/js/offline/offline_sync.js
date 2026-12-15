/* offline_sync.js — the browser glue for the offline outbox (design.md §6).

   Wires the pure flush logic (outbox.js) to IndexedDB and fetch: queues
   check-ins and deletes made while offline, flushes the outbox on load and
   whenever the connection returns, and surfaces what is queued or stuck. It
   is enhancement only — every page works with JS disabled, and nothing here
   runs unless this script is included.

   The flush logic itself is loaded as an ES module (outbox.js) via dynamic
   import, so the queueing and UI below are available even before it arrives.

   Loaded as a classic script after idb.js; it needs window.idb. */

(function () {
  "use strict";

  var DB_NAME = "threebeers-offline";
  var STORES = ["meta", "outbox"]; // the same stores catalog.js opens
  var OUTBOX = "outbox";

  var idbDb = null; // IndexedDB handle
  var flushQueue = null; // the pure flush logic, once outbox.js loads
  var flushing = false; // one flush at a time

  // --- ids (design.md §4: client-generated UUIDv7) --------------------------

  function newId() {
    var bytes = crypto.getRandomValues(new Uint8Array(16));
    var timestamp = BigInt(Date.now());
    for (var i = 0; i < 6; i += 1) {
      bytes[i] = Number((timestamp >> BigInt(8 * (5 - i))) & 0xffn);
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x70; // version 7
    bytes[8] = (bytes[8] & 0x3f) | 0x80; // variant
    var hex = "";
    for (var j = 0; j < 16; j += 1) {
      hex += bytes[j].toString(16).padStart(2, "0");
    }
    return (
      hex.slice(0, 8) + "-" + hex.slice(8, 12) + "-" + hex.slice(12, 16) +
      "-" + hex.slice(16, 20) + "-" + hex.slice(20)
    );
  }

  // --- CSRF (design.md §10: API writes carry the token in a header) --------

  function csrfToken() {
    var input = document.querySelector('input[name="csrf_token"]');
    return input ? input.value : "";
  }

  // --- adapters: the server calls the flush logic makes ---------------------

  function jsonHeaders(withBody) {
    var headers = { "X-CSRF-Token": csrfToken() };
    if (withBody) {
      headers["Content-Type"] = "application/json";
    }
    return headers;
  }

  var adapters = {
    postCheckins: async function (batch) {
      var response = await fetch("/api/checkins", {
        method: "POST",
        headers: jsonHeaders(true),
        body: JSON.stringify({ checkins: batch }),
      });
      if (!response.ok) {
        var detail = await readDetail(response);
        return {
          accepted: [],
          rejected: batch.map(function (body) {
            return { id: body.id, error: detail };
          }),
        };
      }
      return response.json();
    },
    postDrink: async function (record) {
      return postCatalog("/api/drinks", record.payload);
    },
    postProducer: async function (record) {
      return postCatalog("/api/producers", record.payload);
    },
    postPhoto: async function (record, photo) {
      var form = new FormData();
      form.append("checkin_id", record.id);
      form.append("photo_id", photo.id);
      form.append(
        "file",
        new Blob([photo.bytes], { type: photo.type || "image/jpeg" }),
        photo.name || "photo.jpg"
      );
      var response = await fetch("/api/photos", {
        method: "POST",
        headers: { "X-CSRF-Token": csrfToken() },
        body: form,
      });
      return settleFrom(response);
    },
    deleteCheckin: async function (record) {
      var response = await fetch("/api/checkins/" + encodeURIComponent(record.payload.checkin_id), {
        method: "DELETE",
        headers: jsonHeaders(false),
      });
      return settleFrom(response);
    },
  };

  async function postCatalog(path, payload) {
    var response = await fetch(path, {
      method: "POST",
      headers: jsonHeaders(true),
      body: JSON.stringify(payload),
    });
    return settleFrom(response);
  }

  async function readDetail(response) {
    try {
      var body = await response.json();
      return body.detail || "the server did not accept it";
    } catch (e) {
      return "the server did not accept it";
    }
  }

  async function settleFrom(response) {
    if (response.ok) {
      return { ok: true };
    }
    return { ok: false, error: await readDetail(response) };
  }

  // --- queueing --------------------------------------------------------------

  function openIdb() {
    return window.idb.open(DB_NAME, STORES);
  }

  function pendingRecords() {
    return window.idb.getAll(idbDb, OUTBOX);
  }

  function saveRecord(record) {
    return window.idb.put(idbDb, OUTBOX, record);
  }

  function removeRecords(ids) {
    return Promise.all(
      ids.map(function (id) {
        return window.idb.delete(idbDb, OUTBOX, id);
      })
    );
  }

  // Queue a check-in made while offline. The drink must already be chosen (a
  // drink_id); the local picker that makes that possible offline lands with
  // the next slice. Photo bytes ride along in the record (design.md §6).
  async function queueCheckin(form) {
    var drinkId = form.querySelector("#drink-id").value;
    if (!drinkId) {
      return false;
    }
    var photoInputs = form.querySelectorAll('input[name="photos"]');
    var files = [];
    photoInputs.forEach(function (input) {
      if (input.files) {
        for (var i = 0; i < input.files.length; i += 1) {
          files.push(input.files[i]);
        }
      }
    });
    var photos = [];
    for (var i = 0; i < files.length; i += 1) {
      var bytes = await files[i].arrayBuffer();
      photos.push({
        id: newId(),
        name: files[i].name,
        type: files[i].type,
        bytes: bytes,
      });
    }
    var rating = form.querySelector('input[name="rating"]').value;
    await saveRecord({
      id: newId(),
      op: "checkin",
      payload: {
        drink_id: drinkId,
        rating: rating === "" ? null : Number(rating),
        note: form.querySelector('textarea[name="note"]').value || null,
        venue: form.querySelector('input[name="venue"]').value || null,
        created_at: new Date().toISOString(),
        photos: photos,
      },
      created_at: new Date().toISOString(),
      status: "pending",
      last_error: null,
    });
    return true;
  }

  // Queue a check-in delete made while offline.
  async function queueDelete(checkinId) {
    await saveRecord({
      id: newId(),
      op: "delete",
      payload: { checkin_id: checkinId },
      created_at: new Date().toISOString(),
      status: "pending",
      last_error: null,
    });
  }

  // --- flushing --------------------------------------------------------------

  async function flush() {
    if (flushing || !flushQueue || !navigator.onLine) {
      return;
    }
    flushing = true;
    try {
      var records = await pendingRecords();
      var result = await flushQueue(records, adapters);
      await removeRecords(result.sent);
      for (var i = 0; i < result.stuck.length; i += 1) {
        await saveRecord(result.stuck[i]);
      }
      await render();
    } catch (e) {
      // A failed flush leaves the records as they were; the next trigger
      // retries. Never drop.
    } finally {
      flushing = false;
    }
  }

  // --- the queued / stuck surface (design.md §6: never a hidden log) --------

  async function render() {
    var mount = document.getElementById("offline-status");
    if (!mount || !idbDb) {
      return;
    }
    var records = await pendingRecords();
    var pending = records.filter(function (record) {
      return record.status !== "stuck";
    });
    var stuck = records.filter(function (record) {
      return record.status === "stuck";
    });
    mount.innerHTML = "";
    if (pending.length) {
      var queued = document.createElement("p");
      queued.className = "offline-queued";
      queued.textContent =
        pending.length === 1
          ? "1 drink is queued — it will sync when connected."
          : pending.length + " drinks are queued — they will sync when connected.";
      mount.appendChild(queued);
    }
    if (stuck.length) {
      var stuckHeading = document.createElement("p");
      stuckHeading.className = "offline-stuck";
      stuckHeading.textContent = stuck.length === 1
        ? "1 entry could not sync:"
        : stuck.length + " entries could not sync:";
      mount.appendChild(stuckHeading);
      var list = document.createElement("ul");
      stuck.forEach(function (record) {
        var item = document.createElement("li");
        item.textContent = record.last_error || "it did not sync";
        list.appendChild(item);
      });
      mount.appendChild(list);
    }
  }

  // --- form wiring ------------------------------------------------------------

  function wireCheckinForm() {
    var form = document.querySelector('form[action="/checkins/new"]');
    if (!form) {
      return;
    }
    form.addEventListener("submit", function (event) {
      // Offline with a drink chosen: queue instead of posting. Otherwise the
      // form posts as usual (and fails visibly offline — design.md §2).
      if (!navigator.onLine && form.querySelector("#drink-id").value) {
        event.preventDefault();
        queueCheckin(form).then(function () {
          window.location = "/";
        });
      }
    });
  }

  function wireDeleteForm() {
    var form = document.querySelector('form[action$="/delete"]');
    if (!form) {
      return;
    }
    var match = form.action.match(/\/checkins\/([^/]+)\/delete$/);
    var checkinId = match ? match[1] : null;
    if (!checkinId) {
      return;
    }
    form.addEventListener("submit", function (event) {
      if (!navigator.onLine) {
        event.preventDefault();
        queueDelete(checkinId).then(function () {
          window.location = "/";
        });
      }
    });
  }

  // --- lifecycle --------------------------------------------------------------

  function init() {
    // The flush logic is an ES module; load it without blocking the queueing
    // and UI wiring below.
    var outboxReady = import("/static/js/offline/outbox.js")
      .then(function (module) {
        flushQueue = module.flushQueue;
      })
      .catch(function () {
        /* the outbox simply will not flush this session */
      });

    if (!("indexedDB" in window)) {
      return;
    }
    var idbReady = openIdb()
      .then(function (opened) {
        idbDb = opened;
        wireCheckinForm();
        wireDeleteForm();
        return render();
      })
      .catch(function () {
        /* no IndexedDB: the offline features stay off */
      });

    window.addEventListener("online", flush);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") {
        flush();
      }
    });

    // Flush once the flush logic and the database are both ready, so a pending
    // outbox syncs on load instead of waiting for the next trigger.
    Promise.all([outboxReady, idbReady]).then(flush);
  }

  init();
})();