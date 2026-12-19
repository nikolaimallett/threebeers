/* offline_forms.js — the form side of the offline outbox (design.md §6).

   Wires the check-in, delete, drink, producer, and edit forms to the queue
   (offline_sync.js) and fills the chained forms from the queued records, so
   an offline submission queues instead of dying at the network and the
   producer -> drink -> check-in chain continues without a server
   round-trip. It is enhancement only — every page works with JS disabled,
   and nothing here runs unless this script and offline_sync.js are both
   included. */

(function () {
  "use strict";

  if (!window.offlineSync) {
    // The queue is not on the page; the offline features stay off.
    return;
  }

  var sync = window.offlineSync;

  // --- where a queued row sends the browser -----------------------------------

  // The same handoff the server would have made, with the queued row's id
  // riding in the URL so the next form in the chain can fill itself from the
  // outbox.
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

  // The producer field's error slot, same deal as the drink field's.
  function showProducerError(form, message) {
    var slot = form.querySelector("#producer-error");
    if (!slot) {
      slot = document.createElement("span");
      slot.id = "producer-error";
      slot.className = "error";
      slot.setAttribute("role", "alert");
      var anchor = form.querySelector("#producer-pick-results");
      if (anchor) {
        anchor.parentNode.insertBefore(slot, anchor.nextSibling);
      } else {
        form.appendChild(slot);
      }
    }
    slot.textContent = message;
  }

  // The producer field's offline stand-in for the server's producer_name
  // resolution (flows.md: create drink / edit drink): a picked producer
  // already rides the hidden field; a typed-but-unpicked name resolves
  // against the local catalog. On success it sets the hidden field and calls
  // onResolved; on failure it says so in the form — the queue never holds a
  // drink whose producer is unresolved.
  function resolveProducerField(form, onResolved) {
    var producerId = form.querySelector("#producer-id").value;
    if (producerId) {
      onResolved(producerId);
      return;
    }
    var name = form.querySelector("#producer-search").value.trim();
    if (!name) {
      showProducerError(form, "Producer is required.");
      return;
    }
    if (!window.catalog || !window.catalog.isReady()) {
      showProducerError(form, "The offline catalog is not available.");
      return;
    }
    window.catalog
      .searchProducers(name)
      .then(function (rows) {
        if (rows.length === 1 && rows[0].id) {
          form.querySelector("#producer-id").value = rows[0].id;
          onResolved(rows[0].id);
        } else if (rows.length > 1) {
          showProducerError(form, "Multiple producers match that name.");
        } else {
          showProducerError(form, "No producer matches that name.");
        }
      })
      .catch(function () {
        showProducerError(form, "The offline catalog is not available.");
      });
  }

  // Queue the check-in and leave for the timeline. A queue that cannot be
  // written says so in the form: posting as usual would only fail at the
  // network, offline.
  function queueAndRedirect(form) {
    sync.queueCheckin(form)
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
        sync.queueDelete(checkinId)
          .then(function () {
            window.location = "/";
          })
          .catch(function () {
            form.submit();
          });
      }
    });
  }

  // The drink creation form queues offline like the others, with one step
  // more: its producer field is a search, so a typed-but-unpicked name is
  // resolved against the local catalog first (resolveProducerField). The
  // queue never holds a drink whose producer is unresolved.
  function queueDrinkAndRedirect(form) {
    sync.queueDrink(form)
      .then(function (id) {
        window.location = drinkRedirect(form, id);
      })
      .catch(function () {
        showProducerError(form, "The drink could not be saved.");
      });
  }

  function wireDrinkForm() {
    var form = document.querySelector('form[action="/drinks/new"]');
    if (!form) {
      return;
    }
    form.addEventListener("submit", function (event) {
      if (navigator.onLine) {
        return;
      }
      event.preventDefault();
      resolveProducerField(form, function () {
        queueDrinkAndRedirect(form);
      });
    });
  }

  // The producer creation form queues offline: queue the row, then leave for
  // the next form in the chain (or the timeline).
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

  // The edit form queues offline like the others. Its action names the row it
  // edits (/drinks/{id}/edit or /producers/{id}/edit), so the id is read from
  // the action rather than a field. A drink edit carries its producer: a
  // typed-but-unpicked name resolves against the local catalog first
  // (resolveProducerField), so the queue never holds a move it cannot name.
  // Offline, the queued edit syncs when connected; the browser leaves for the
  // timeline either way.
  function wireEditForm() {
    var form = document.querySelector('form[action$="/edit"]');
    if (!form) {
      return;
    }
    var match = form.action.match(/\/(drinks|producers)\/([^/]+)\/edit$/);
    if (!match) {
      return;
    }
    var isDrink = match[1] === "drinks";
    var rowId = match[2];
    form.addEventListener("submit", function (event) {
      if (navigator.onLine) {
        return;
      }
      event.preventDefault();
      if (isDrink) {
        resolveProducerField(form, function () {
          sync.queueDrinkUpdate(form, rowId)
            .then(function () {
              window.location = "/";
            })
            .catch(function () {
              form.submit();
            });
        });
        return;
      }
      sync.queueProducerUpdate(form, rowId)
        .then(function () {
          window.location = "/";
        })
        .catch(function () {
          form.submit();
        });
    });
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
    sync.pendingRecords().then(function (records) {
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

  // The drink form re-opened after an offline producer creation carries the
  // queued producer's id in the URL: fill the form from the queued record so
  // the chain continues without a server round-trip. An online re-render
  // already carries the name (the server resolves the id), so the filled
  // form is left alone.
  function fillQueuedProducerIntoDrinkForm() {
    var search = document.getElementById("producer-search");
    var producerId = document.getElementById("producer-id");
    if (!search || !producerId) {
      return;
    }
    var wanted = new URLSearchParams(window.location.search).get("producer_id");
    if (!wanted || producerId.value) {
      return;
    }
    sync.pendingRecords().then(function (records) {
      var record = records.find(function (item) {
        return item.op === "producer" && item.id === wanted;
      });
      if (!record) {
        return;
      }
      producerId.value = record.id;
      search.value = (record.payload && record.payload.name) || "";
    });
  }

  // --- wiring --------------------------------------------------------------------

  // The forms wire once the queue's database is open; a page with no
  // database gets no wiring — the offline features stay off (design.md §2).
  sync.ready.then(function (opened) {
    if (!opened) {
      return;
    }
    wireCheckinForm();
    wireDeleteForm();
    wireDrinkForm();
    wireCreateForm('form[action="/producers/new"]', sync.queueProducer, producerRedirect);
    wireEditForm();
    fillQueuedDrinkIntoCheckinForm();
    fillQueuedProducerIntoDrinkForm();
  });
})();