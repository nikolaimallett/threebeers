/* offline_sync.js — the browser glue for the offline outbox (design.md §6).

   Wires the pure flush logic (outbox.js) to IndexedDB and fetch: queues
   check-ins, deletes, and offline-created drinks/producers, flushes the
   outbox on load and whenever the connection returns, and surfaces what is
   queued or stuck. It is enhancement only — every page works with JS
   disabled, and nothing here runs unless this script is included.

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
  // drink_id — the picker or an offline name resolution provides it). Photo
  // bytes ride along in the record (design.md §6).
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
        rating: rating === "" ? null : toNumber(rating),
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

  // Queue a drink created while offline. The producer it names may itself be
  // queued (the producer -> drink chain): the outbox flushes oldest-first, so
  // the producer lands before the drink that points at it.
  async function queueDrink(form) {
    var abv = form.querySelector('input[name="abv"]').value.trim();
    var vintage = form.querySelector('input[name="vintage"]').value.trim();
    var record = {
      id: newId(),
      op: "drink",
      payload: {
        name: form.querySelector('input[name="name"]').value,
        producer_id: form.querySelector('select[name="producer_id"]').value,
        category: form.querySelector('select[name="category"]').value,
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

  // --- form wiring ------------------------------------------------------------

  // Where a queued row sends the browser: the same handoff the server would
  // have made, with the queued row's id riding in the URL so the next form in
  // the chain can fill itself from the outbox.
  function returnToValue(form) {
    var input = form.querySelector('input[name="return_to"]');
    return input ? input.value : "";
  }

  function drinkRedirect(form, id) {
    if (returnToValue(form) === "/checkins/new") {
      return "/checkins/new?drink_id=" + encodeURIComponent(id);
    }
    return "/";
  }

  function producerRedirect(form, id) {
    if (returnToValue(form) === "/drinks/new") {
      return "/drinks/new?producer_id=" + encodeURIComponent(id);
    }
    return "/";
  }

  // Queue a form's submission while offline; if the queue itself cannot be
  // written (no IndexedDB), post the form as usual so the failure is visible
  // rather than silent (design.md §2).
  function queueOrSubmit(form, queue) {
    return function (event) {
      if (!navigator.onLine) {
        event.preventDefault();
        queue(form)
          .then(function (destination) {
            window.location = destination;
          })
          .catch(function () {
            form.submit();
          });
      }
    };
  }

  // The drink field's error slot: the server renders its own span on a
  // re-render (same id); this reuses or creates it, so an offline submit
  // that cannot queue answers in the form instead of dying at the network.
  function showDrinkError(form, message) {
    var slot = form.querySelector("#drink-error");
    if (!slot) {
      slot = document.createElement("span");
      slot.id = "drink-error";
      slot.className = "error";
      slot.setAttribute("role", "alert");
      var anchor = form.querySelector("#pick-results");
      if (anchor) {
        anchor.parentNode.insertBefore(slot, anchor.nextSibling);
      } else {
        form.appendChild(slot);
      }
    }
    slot.textContent = message;
  }

  // Queue the check-in and leave for the timeline. A queue that cannot be
  // written says so in the form: posting as usual would only fail at the
  // network, offline.
  function queueAndRedirect(form) {
    queueCheckin(form)
      .then(function (queued) {
        if (queued) {
          window.location = "/";
        } else {
          showDrinkError(form, "Drink is required.");
        }
      })
      .catch(function () {
        showDrinkError(form, "The check-in could not be saved.");
      });
  }

  function wireCheckinForm() {
    var form = document.querySelector('form[action="/checkins/new"]');
    if (!form) {
      return;
    }
    // Offline, the raw post would die at the network, so it never goes out:
    // the submit queues instead (design.md §6 — never silently drop input).
    // A drink chosen queues straight away; with nothing chosen, the typed
    // name resolves against the local catalog first — the offline stand-in
    // for the server's drink_name resolution (flows.md: check-in). The
    // JS-disabled form still posts as usual and fails visibly (design.md
    // §2); this handler is the JS path.
    form.addEventListener("submit", function (event) {
      if (navigator.onLine) {
        return;
      }
      event.preventDefault();
      var drinkId = form.querySelector("#drink-id").value;
      if (drinkId) {
        queueAndRedirect(form);
        return;
      }
      var name = form.querySelector("#drink-search").value.trim();
      if (!name) {
        showDrinkError(form, "Drink is required.");
        return;
      }
      if (!window.catalog || !window.catalog.isReady()) {
        showDrinkError(form, "The offline catalog is not available.");
        return;
      }
      window.catalog
        .searchDrinks(name)
        .then(function (rows) {
          if (rows.length === 1 && rows[0].id) {
            form.querySelector("#drink-id").value = rows[0].id;
            queueAndRedirect(form);
          } else if (rows.length > 1) {
            showDrinkError(form, "Multiple drinks match that name.");
          } else {
            showDrinkError(form, "No drink matches that name.");
          }
        })
        .catch(function () {
          showDrinkError(form, "The offline catalog is not available.");
        });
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
        queueDelete(checkinId)
          .then(function () {
            window.location = "/";
          })
          .catch(function () {
            form.submit();
          });
      }
    });
  }

  // The drink and producer creation forms queue the same way offline: queue
  // the row, then leave for the next form in the chain (or the timeline).
  function wireCreateForm(selector, queue, redirect) {
    var form = document.querySelector(selector);
    if (!form) {
      return;
    }
    form.addEventListener(
      "submit",
      queueOrSubmit(form, function (f) {
        return queue(f).then(function (id) {
          return redirect(f, id);
        });
      })
    );
  }

  // --- filling forms from the outbox -------------------------------------------

  // The check-in form re-opened after an offline drink creation carries the
  // queued drink's id in the URL: fill the form from the queued record so
  // the chain continues without a server round-trip.
  function fillQueuedDrinkIntoCheckinForm() {
    var search = document.getElementById("drink-search");
    var drinkId = document.getElementById("drink-id");
    if (!search || !drinkId) {
      return;
    }
    var wanted = new URLSearchParams(window.location.search).get("drink_id");
    if (!wanted) {
      return;
    }
    pendingRecords().then(function (records) {
      var record = records.find(function (item) {
        return item.op === "drink" && item.id === wanted;
      });
      if (!record) {
        return;
      }
      drinkId.value = record.id;
      search.value = (record.payload && record.payload.name) || "";
    });
  }

  // The drink form's producer select only holds producers the server knew
  // about when the page rendered: add the queued ones so a producer created
  // offline can be picked, and honour a producer_id the URL names.
  function injectQueuedProducers() {
    var select = document.querySelector('select[name="producer_id"]');
    if (!select) {
      return;
    }
    pendingRecords().then(function (records) {
      records.forEach(function (record) {
        if (record.op !== "producer") {
          return;
        }
        var already = Array.prototype.some.call(select.options, function (option) {
          return option.value === record.id;
        });
        if (already) {
          return;
        }
        var option = document.createElement("option");
        option.value = record.id;
        option.textContent = (record.payload && record.payload.name) + " (queued)";
        select.appendChild(option);
      });
      var wanted = new URLSearchParams(window.location.search).get("producer_id");
      if (!wanted || select.value) {
        return;
      }
      var found = Array.prototype.some.call(select.options, function (option) {
        return option.value === wanted;
      });
      if (found) {
        select.value = wanted;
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
        wireCreateForm('form[action="/drinks/new"]', queueDrink, drinkRedirect);
        wireCreateForm('form[action="/producers/new"]', queueProducer, producerRedirect);
        fillQueuedDrinkIntoCheckinForm();
        injectQueuedProducers();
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