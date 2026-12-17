// Drink picker for the check-in form (flows.md: check-in). Searches the
// local offline catalog first — it answers at once, online or not — then the
// server when online, and merges the two with local winning on id
// (design.md §6). Picking a result sets the hidden drink_id. Without JS the
// form's plain drink_name text input is the fallback — this file is
// enhancement only.
(function () {
  const search = document.getElementById("drink-search");
  const drinkId = document.getElementById("drink-id");
  const results = document.getElementById("pick-results");
  if (!search || !drinkId || !results) {
    return;
  }

  let timer = null;
  let sequence = 0;

  // The offline sync answers a drink error in the form under #drink-error
  // (server- or client-rendered); a changed drink field makes it stale, so
  // it goes with the change.
  function clearDrinkError() {
    const error = document.getElementById("drink-error");
    if (error) {
      error.remove();
    }
  }

  search.addEventListener("input", function () {
    // Editing invalidates a previous pick; the server falls back to
    // resolving drink_name.
    drinkId.value = "";
    clearDrinkError();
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
      typeof window.catalog.searchDrinks !== "function" ||
      !window.catalog.isReady()
    ) {
      return Promise.resolve([]);
    }
    return window.catalog.searchDrinks(query).catch(function () {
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
        const label =
          row.name + " — " + (row.producer_name || "") + ", " + (row.category || "");
        return (
          '<li><button type="button" data-drink-id="' +
          escapeHtml(row.id) +
          '" data-drink-name="' +
          escapeHtml(row.name) +
          '">' +
          escapeHtml(label) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // The same handoff the server offers when nothing matched: the drink
  // creation form, pre-filled, returning here with the drink chosen.
  function noMatchesHtml(query) {
    const url =
      "/drinks/new?name=" +
      encodeURIComponent(query.trim()) +
      "&return_to=/checkins/new";
    return '<p>No matches. <a href="' + url + '">Create this drink</a></p>';
  }

  // Merge local and server picks: local wins on id (design.md §6). When
  // nothing matched anywhere, the typing search offers the create hand-off
  // itself; the on-load search stays quiet, because a re-rendered form
  // already carries the server's hint (flows.md: check-in).
  function mergePicks(localHtml, serverHtml, onLoad) {
    const parser = new DOMParser();
    const localDoc = parser.parseFromString("<body>" + localHtml + "</body>", "text/html");
    const serverDoc = parser.parseFromString("<body>" + serverHtml + "</body>", "text/html");
    const seen = {};
    const items = [];
    [localDoc, serverDoc].forEach(function (doc) {
      doc.querySelectorAll("li").forEach(function (item) {
        const button = item.querySelector("[data-drink-id]");
        const id = button && button.getAttribute("data-drink-id");
        if (!id || seen[id]) {
          return;
        }
        seen[id] = true;
        items.push(item.outerHTML);
      });
    });
    if (items.length) {
      return '<ul class="pick-results">' + items.join("") + "</ul>";
    }
    if (onLoad) {
      return "";
    }
    const message = serverDoc.querySelector("p");
    return message ? message.outerHTML : noMatchesHtml(search.value);
  }

  function searchCatalog(onLoad) {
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
        const local = pickHtml(rows);
        // The on-load search defers to the form's own create hint rather
        // than repeating it.
        results.innerHTML = local || (onLoad ? "" : noMatchesHtml(query));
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

    fetch("/checkins/pick?q=" + encodeURIComponent(query))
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
            results.innerHTML = mergePicks(pickHtml(rows), html, onLoad);
          }
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; the form's drink_name fallback still resolves a typed name
        // on submit.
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
    const item = event.target.closest("[data-drink-id]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale results cannot reappear over it.
    clearTimeout(timer);
    sequence += 1;
    drinkId.value = item.getAttribute("data-drink-id");
    search.value = item.getAttribute("data-drink-name");
    results.innerHTML = "";
    clearDrinkError();
  });

  // A form re-rendered after a failed submit carries the typed name without
  // a selection: search it once on load, so the right drink is a click away
  // instead of a dead end. The form already offers the "create this drink"
  // hand-off for a name that matched nothing, so this search surfaces matches
  // and stays quiet otherwise rather than repeating the hint.
  if (search.value.trim() && !drinkId.value) {
    searchCatalog(true);
  }
})();