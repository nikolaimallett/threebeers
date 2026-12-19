// Producer picker for the drink form (flows.md: create drink). Searches the
// local offline catalog first — it answers at once, online or not — then the
// server when online, and merges the two with local winning on id
// (design.md §6). Picking a result sets the hidden producer_id. Without JS
// the form's plain producer_name text input is the fallback — this file is
// enhancement only, and the shared pieces live in picker.js.
(function () {
  const search = document.getElementById("producer-search");
  const producerId = document.getElementById("producer-id");
  const results = document.getElementById("producer-pick-results");
  if (!search || !producerId || !results || !window.picker) {
    return;
  }

  // The same markup the server's pick rows carry, so a pick behaves
  // identically wherever the row came from.
  function pickHtml(rows) {
    if (!rows.length) {
      return "";
    }
    const items = rows
      .map(function (row) {
        const label = row.kind ? row.name + " — " + row.kind : row.name;
        return (
          '<li><button type="button" data-producer-id="' +
          window.picker.escapeHtml(row.id) +
          '" data-producer-name="' +
          window.picker.escapeHtml(row.name) +
          '">' +
          window.picker.escapeHtml(label) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // The producer field's error slot: the offline sync answers a producer
  // error in the form under #producer-error (server- or client-rendered); a
  // changed producer field makes it stale, so it goes with the change.
  function clearProducerError() {
    const error = document.getElementById("producer-error");
    if (error) {
      error.remove();
    }
  }

  const runner = window.picker.runLatest(searchCatalog, 300);

  search.addEventListener("input", function () {
    // Editing invalidates a previous pick; the server falls back to
    // resolving producer_name.
    producerId.value = "";
    clearProducerError();
    runner.trigger();
  });

  function searchCatalog(run) {
    const query = search.value.trim();
    if (!query) {
      results.innerHTML = "";
      return;
    }

    // The local catalog answers through the worker (asynchronously); the
    // server may add more when online. Local wins on id.
    const localRows = window.picker.localSearch("searchProducers", query);

    if (!navigator.onLine) {
      localRows.then(function (rows) {
        if (runner.isCurrent(run)) {
          results.innerHTML = pickHtml(rows);
        }
      });
      return;
    }

    // Show the local rows when they arrive; the server may add more.
    localRows.then(function (rows) {
      const local = pickHtml(rows);
      if (runner.isCurrent(run) && local) {
        results.innerHTML = local;
      }
    });

    fetch("/producers/pick?q=" + encodeURIComponent(query))
      .then(function (response) {
        if (!response.ok) {
          throw new Error("the server did not answer");
        }
        return response.json();
      })
      .then(function (data) {
        // A newer keystroke may have won the race; only the latest result
        // may be shown.
        if (!runner.isCurrent(run)) {
          return;
        }
        return localRows.then(function (rows) {
          if (!runner.isCurrent(run)) {
            return;
          }
          const merged = window.picker.mergeByKey(rows, data.producers || [], function (row) {
            return row.id;
          });
          results.innerHTML = pickHtml(merged);
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; the form's producer_name fallback still resolves a typed
        // name on submit.
        if (!runner.isCurrent(run)) {
          return;
        }
        localRows.then(function (rows) {
          if (runner.isCurrent(run)) {
            results.innerHTML = pickHtml(rows);
          }
        });
      });
  }

  results.addEventListener("click", function (event) {
    const item = event.target.closest("[data-producer-id]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale results cannot reappear over it.
    runner.invalidate();
    producerId.value = item.getAttribute("data-producer-id");
    search.value = item.getAttribute("data-producer-name");
    results.innerHTML = "";
    clearProducerError();
  });

  // A form re-rendered after a failed submit carries the typed name without
  // a selection: search it once on load, so the right producer is a click
  // away instead of a dead end.
  if (search.value.trim() && !producerId.value) {
    runner.runNow();
  }
})();