/* offline_sync.js — the offline outbox: queueing, flushing, and the queued /
   stuck surface (design.md §6).

   Queues check-ins, deletes, and offline-created drinks/producers into
   IndexedDB, flushes the queue through the pure logic in outbox.js on load
   and whenever the connection returns, and surfaces what is queued or stuck.
   It is enhancement only — every page works with JS disabled, and nothing
   here runs unless this script is included.

   The form side — wiring the check-in, delete, drink, producer, and edit
   forms to this queue and filling the chained forms from it — lives in
   offline_forms.js, which loads after this file and consumes the
   window.offlineSync surface it exposes.

   The flush logic itself is loaded as an ES module (outbox.js) via dynamic
   import, so the queueing and UI below are available even before it arrives.

   Loaded as a classic script after idb.js; it needs window.idb. */

(function () {
  "use strict";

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
      // The API stores the row under the record's client-generated id
      // (design.md §5), so the id rides in the body.
      return postCatalog("/api/drinks", withId(record));
    },
    postProducer: async function (record) {
      return postCatalog("/api/producers", withId(record));
    },
    updateDrink: async function (record) {
      // The row is addressed by its own id in the path; the payload carries
      // the edited fields (design.md §5).
      return postCatalog(
        "/api/drinks/" + encodeURIComponent(record.payload.drink_id),
        record.payload
      );
    },
    updateProducer: async function (record) {
      return postCatalog(
        "/api/producers/" + encodeURIComponent(record.payload.producer_id),
        record.payload
      );
    },
    deleteCheckin: async function (record) {
      var response = await fetch("/api/checkins/" + encodeURIComponent(record.payload.checkin_id), {
        method: "DELETE",
        headers: jsonHeaders(false),
      });
      return settleFrom(response);
    },
  };

  // The record's id is the id the server stores the row under (design.md §5);
  // the payload carries the fields, the record carries the identity.
  function withId(record) {
    return Object.assign({}, record.payload || {}, { id: record.id });
  }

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
    return window.idb.open(window.idb.DB_NAME, window.idb.STORES);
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
  // drink_id — the picker or an offline name resolution provides it).
  async function queueCheckin(form) {
    var drinkId = form.querySelector("#drink-id").value;
    if (!drinkId) {
      return false;
    }
    var rating = form.querySelector('input[name="rating"]').value;
    await saveRecord({
      id: newId(),
      op: "checkin",
      payload: {
        drink_id: drinkId,
        rating: rating === "" ? null : toNumber(rating),
        note: form.querySelector('textarea[name="note"]').value || null,
        venue: form.querySelector('input[name="venue"]').value || null,
        created_at: new Date().toISOString(),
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

  // A value the server would refuse rides along as typed — the item goes
  // stuck with the server's own error — instead of being silently mangled.
  function toNumber(raw) {
    var value = Number(raw);
    return isFinite(value) ? value : raw;
  }

  // Offline-created rows are inserted into the local catalog on creation so
  // they are searchable offline right away (design.md §6). A catalog that is
  // not ready yet (an offline first run, before any snapshot has arrived)
  // simply does not get the row; the queued record is what matters.
  function insertIntoCatalog(op, record) {
    if (!window.catalog || !window.catalog.isReady()) {
      return Promise.resolve();
    }
    var row = Object.assign({ id: record.id }, record.payload);
    var inserted =
      op === "drink"
        ? window.catalog.insertDrink(row)
        : window.catalog.insertProducer(row);
    return inserted.catch(function () {
      /* the queue stands on its own */
    });
  }

  // The tags field's names: comma-separated, stripped, empties dropped,
  // deduped case-insensitively — the client-side mirror of the server's
  // cleaning, so the queued record carries clean names. The server dedupes
  // again on flush; this only keeps the record tidy.
  function tagNames(raw) {
    var seen = {};
    var names = [];
    raw.split(",").forEach(function (part) {
      var name = part.trim();
      var key = name.toLowerCase();
      if (name && !seen[key]) {
        seen[key] = true;
        names.push(name);
      }
    });
    return names;
  }

  // Queue a drink created while offline. The producer it names may itself be
  // queued (the producer -> drink chain): the outbox flushes oldest-first, so
  // the producer lands before the drink that points at it. Tags ride the
  // creation record (design.md §6); the server resolves them on flush.
  async function queueDrink(form) {
    var abv = form.querySelector('input[name="abv"]').value.trim();
    var vintage = form.querySelector('input[name="vintage"]').value.trim();
    var record = {
      id: newId(),
      op: "drink",
      payload: {
        name: form.querySelector('input[name="name"]').value,
        producer_id: form.querySelector('input[name="producer_id"]').value,
        category: form.querySelector('select[name="category"]').value,
        tags: tagNames(form.querySelector('input[name="tags"]').value),
        style: form.querySelector('input[name="style"]').value || null,
        abv: abv === "" ? null : toNumber(abv),
        vintage: vintage === "" ? null : toNumber(vintage),
        notes: form.querySelector('textarea[name="notes"]').value || null,
        created_at: new Date().toISOString(),
      },
      created_at: new Date().toISOString(),
      status: "pending",
      last_error: null,
    };
    await saveRecord(record);
    await insertIntoCatalog("drink", record);
    return record.id;
  }

  // Queue a producer created while offline.
  async function queueProducer(form) {
    var record = {
      id: newId(),
      op: "producer",
      payload: {
        name: form.querySelector('input[name="name"]').value,
        kind: form.querySelector('select[name="kind"]').value,
        location: form.querySelector('input[name="location"]').value || null,
        notes: form.querySelector('textarea[name="notes"]').value || null,
        created_at: new Date().toISOString(),
      },
      created_at: new Date().toISOString(),
      status: "pending",
      last_error: null,
    };
    await saveRecord(record);
    await insertIntoCatalog("producer", record);
    return record.id;
  }

  // Queue a drink edit made while offline. The row already exists — its id
  // rides in the form's action — so this is a separate op that flushes after
  // any create that precedes it (design.md §6). The producer rides the edit
  // too: the form carries it, so a move flushes with the row. The local
  // catalog is left to the changes delta that follows the flush.
  async function queueDrinkUpdate(form, drinkId) {
    var abv = form.querySelector('input[name="abv"]').value.trim();
    var vintage = form.querySelector('input[name="vintage"]').value.trim();
    await saveRecord({
      id: newId(),
      op: "drink_update",
      payload: {
        drink_id: drinkId,
        producer_id: form.querySelector('input[name="producer_id"]').value || null,
        name: form.querySelector('input[name="name"]').value,
        category: form.querySelector('select[name="category"]').value,
        tags: tagNames(form.querySelector('input[name="tags"]').value),
        style: form.querySelector('input[name="style"]').value || null,
        abv: abv === "" ? null : toNumber(abv),
        vintage: vintage === "" ? null : toNumber(vintage),
        notes: form.querySelector('textarea[name="notes"]').value || null,
      },
      created_at: new Date().toISOString(),
      status: "pending",
      last_error: null,
    });
  }

  // Queue a producer edit made while offline.
  async function queueProducerUpdate(form, producerId) {
    await saveRecord({
      id: newId(),
      op: "producer_update",
      payload: {
        producer_id: producerId,
        name: form.querySelector('input[name="name"]').value,
        kind: form.querySelector('select[name="kind"]').value,
        location: form.querySelector('input[name="location"]').value || null,
        notes: form.querySelector('textarea[name="notes"]').value || null,
      },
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

  // What a queued record is called on the surface. The queue holds check-ins,
  // deletes, drinks, and producers alike; the copy used to say "drinks" for
  // all of them, so each now names itself.
  var OP_NOUNS = {
    checkin: "check-in",
    delete: "deletion",
    drink: "drink",
    producer: "producer",
    drink_update: "drink edit",
    producer_update: "producer edit",
  };

  function queuedCopy(records) {
    var counts = {};
    records.forEach(function (record) {
      var noun = OP_NOUNS[record.op] || "item";
      counts[noun] = (counts[noun] || 0) + 1;
    });
    var parts = Object.keys(counts).sort().map(function (noun) {
      return counts[noun] === 1 ? "1 " + noun : counts[noun] + " " + noun + "s";
    });
    var list =
      parts.length === 1
        ? parts[0]
        : parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1];
    return (
      list +
      (records.length === 1
        ? " is queued — it will sync when connected."
        : " are queued — they will sync when connected.")
    );
  }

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
      queued.textContent = queuedCopy(pending);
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

  // --- lifecycle --------------------------------------------------------------

  // The database handle the queueing writes through. The form wiring waits on
  // `ready` before it wires, so a page with no database gets no wiring — the
  // offline features stay off (design.md §2: never silently drop input; a
  // queue that cannot be written says so).
  var ready = Promise.resolve(false);
  if ("indexedDB" in window) {
    ready = openIdb()
      .then(function (opened) {
        idbDb = opened;
        return true;
      })
      .catch(function () {
        return false;
      });

    // The flush logic is an ES module; load it without blocking the queueing
    // and UI wiring above.
    var outboxReady = import("/static/js/offline/outbox.js")
      .then(function (module) {
        flushQueue = module.flushQueue;
      })
      .catch(function () {
        /* the outbox simply will not flush this session */
      });

    window.addEventListener("online", flush);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") {
        flush();
      }
    });

    // The queued / stuck surface renders once the database is open — before
    // any flush, and whether or not the flush logic ever arrives.
    ready.then(function (opened) {
      if (opened) {
        render();
      }
    });

    // Flush once the flush logic and the database are both ready, so a pending
    // outbox syncs on load instead of waiting for the next trigger.
    Promise.all([outboxReady, ready]).then(flush);
  }

  // The surface the form wiring (offline_forms.js) consumes.
  window.offlineSync = {
    ready: ready,
    pendingRecords: pendingRecords,
    queueCheckin: queueCheckin,
    queueDelete: queueDelete,
    queueDrink: queueDrink,
    queueProducer: queueProducer,
    queueDrinkUpdate: queueDrinkUpdate,
    queueProducerUpdate: queueProducerUpdate,
  };
})();