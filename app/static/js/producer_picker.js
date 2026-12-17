// Producer picker for the drink form (flows.md: create drink). Searches the
// local offline catalog first — it answers at once, online or not — then the
// server when online, and merges the two with local winning on id
// (design.md §6). Picking a result sets the hidden producer_id. Without JS
// the form's plain producer_name text input is the fallback — this file is
// enhancement only.
(function () {
  const search = document.getElementById("producer-search");
  const producerId = document.getElementById("producer-id");
  const results = document.getElementById("producer-pick-results");
  if (!search || !producerId || !results) {
    return;
  }

  let timer = null;
  let sequence = 0;

  // The offline sync answers a producer error in the form under
  // #producer-error (server- or client-rendered); a changed producer field
  // makes it stale, so it goes with the change.
  function clearProducerError() {
    const error = document.getElementById("producer-error");
    if (error) {
      error.remove();
    }
  }

  search.addEventListener("input", function () {
    // Editing invalidates a previous pick; the server falls back to
    // resolving producer_name.
    producerId.value = "";
    clearProducerError();
    clearTimeout(timer);
    timer = setTimeout(searchCatalog, 300);
  });

  // The local catalog answers through the worker, online or not; it is absent
  // on a first run before any snapshot has arrived, and a failed search must
  // not take the picker down with it. A half-updated shell can carry an old
  // catalog.js without this picker's method — the guard checks the method
  // itself, so a missing one means no local rows, not a dead search.
  function localSearch(query) {
    if (
      !window.catalog ||
      typeof window.catalog.searchProducers !== "function" ||
      !window.catalog.isReady()
    ) {
      return Promise.resolve([]);
    }
    return window.catalog.searchProducers(query).catch(function () {
      return [];
    });
  }

  function escapeHtml(value) {
    const entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
    return String(value == null ? "" : value).replace(
      /[&<>"']/g,
      function (char) {
        return entities[char];
      }
    );
  }

  // The same markup the server's pick partial renders, so a pick behaves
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
          escapeHtml(row.id) +
          '" data-producer-name="' +
          escapeHtml(row.name) +
          '">' +
          escapeHtml(label) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // Merge local and server picks: local wins on id (design.md §6).
  function mergePicks(localHtml, serverHtml) {
    const parser = new DOMParser();
    const localDoc = parser.parseFromString("<body>" + localHtml + "</body>", "text/html");
    const serverDoc = parser.parseFromString("<body>" + serverHtml + "</body>", "text/html");
    const seen = {};
    const items = [];
    [localDoc, serverDoc].forEach(function (doc) {
      doc.querySelectorAll("li").forEach(function (item) {
        const button = item.querySelector("[data-producer-id]");
        const id = button && button.getAttribute("data-producer-id");
        if (!id || seen[id]) {
          return;
        }
        seen[id] = true;
        items.push(item.outerHTML);
      });
    });
    return items.length ? '<ul class="pick-results">' + items.join("") + "</ul>" : "";
  }

  function searchCatalog() {
    const query = search.value.trim();
    sequence += 1;
    const requested = sequence;
    if (!query) {
      results.innerHTML = "";
      return;
    }

    // The local catalog answers through the worker (asynchronously); the
    // server may add more when online. Local wins on id.
    const localRows = localSearch(query);

    if (!navigator.onLine) {
      localRows.then(function (rows) {
        if (requested !== sequence) {
          return;
        }
        results.innerHTML = pickHtml(rows);
      });
      return;
    }

    // Show the local rows when they arrive; the server may add more.
    localRows.then(function (rows) {
      const local = pickHtml(rows);
      if (requested === sequence && local) {
        results.innerHTML = local;
      }
    });

    fetch("/producers/pick?q=" + encodeURIComponent(query))
      .then(function (response) {
        if (!response.ok) {
          throw new Error("the server did not answer");
        }
        return response.text();
      })
      .then(function (html) {
        // A newer keystroke may have won the race; only the latest result
        // may be shown.
        if (requested !== sequence) {
          return;
        }
        return localRows.then(function (rows) {
          if (requested === sequence) {
            results.innerHTML = mergePicks(pickHtml(rows), html);
          }
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; the form's producer_name fallback still resolves a typed
        // name on submit.
        if (requested === sequence) {
          localRows.then(function (rows) {
            if (requested === sequence) {
              results.innerHTML = pickHtml(rows);
            }
          });
        }
      });
  }

  results.addEventListener("click", function (event) {
    const item = event.target.closest("[data-producer-id]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale results cannot reappear over it.
    clearTimeout(timer);
    sequence += 1;
    producerId.value = item.getAttribute("data-producer-id");
    search.value = item.getAttribute("data-producer-name");
    results.innerHTML = "";
    clearProducerError();
  });

  // A form re-rendered after a failed submit carries the typed name without
  // a selection: search it once on load, so the right producer is a click
  // away instead of a dead end.
  if (search.value.trim() && !producerId.value) {
    searchCatalog();
  }
})();