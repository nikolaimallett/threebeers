// Drink picker for the check-in form (flows.md: check-in). Searches the
// local offline catalog first — it answers at once, online or not — then the
// server when online, and merges the two with local winning on id
// (design.md §6). Picking a result sets the hidden drink_id. Without JS the
// form's plain drink_name text input is the fallback — this file is
// enhancement only, and the shared pieces live in picker.js.
(function () {
  const search = document.getElementById("drink-search");
  const drinkId = document.getElementById("drink-id");
  const results = document.getElementById("pick-results");
  if (!search || !drinkId || !results || !window.picker) {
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
        const label =
          row.name + " — " + (row.producer_name || "") + ", " + (row.category || "");
        return (
          '<li><button type="button" data-drink-id="' +
          window.picker.escapeHtml(row.id) +
          '" data-drink-name="' +
          window.picker.escapeHtml(row.name) +
          '">' +
          window.picker.escapeHtml(label) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // The same handoff the server offers when nothing matched: the drink
  // creation form, pre-filled, returning here with the drink chosen. Used on
  // the offline path, where the server does not answer; the online path uses
  // the create_url the server sends.
  function noMatchesHtml(query) {
    const url =
      "/drinks/new?name=" +
      encodeURIComponent(query.trim()) +
      "&return_to=/checkins/new";
    return '<p>No matches. <a href="' + url + '">Create this drink</a></p>';
  }

  // The server's handoff, as the no-match message.
  function createHandoffHtml(url) {
    return '<p>No matches. <a href="' + window.picker.escapeHtml(url) + '">Create this drink</a></p>';
  }

  // The drink field's error slot: the offline sync answers a drink error in
  // the form under #drink-error (server- or client-rendered); a changed drink
  // field makes it stale, so it goes with the change.
  function clearDrinkError() {
    const error = document.getElementById("drink-error");
    if (error) {
      error.remove();
    }
  }

  const runner = window.picker.runLatest(searchCatalog, 300);

  search.addEventListener("input", function () {
    // Editing invalidates a previous pick; the server falls back to
    // resolving drink_name.
    drinkId.value = "";
    clearDrinkError();
    runner.trigger();
  });

  function searchCatalog(run, onLoad) {
    const query = search.value.trim();
    if (!query) {
      results.innerHTML = "";
      return;
    }

    // The local catalog answers through the worker (asynchronously); the
    // server may add more when online. Local wins on id.
    const localRows = window.picker.localSearch("searchDrinks", query);

    if (!navigator.onLine) {
      localRows.then(function (rows) {
        if (!runner.isCurrent(run)) {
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
      if (runner.isCurrent(run) && local) {
        results.innerHTML = local;
      }
    });

    fetch("/checkins/pick?q=" + encodeURIComponent(query))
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
          const merged = window.picker.mergeByKey(rows, data.drinks || [], function (row) {
            return row.id;
          });
          if (merged.length) {
            results.innerHTML = pickHtml(merged);
            return;
          }
          // Nothing matched anywhere. The on-load search stays quiet,
          // because a re-rendered form already carries the server's hint
          // (flows.md: check-in); the typing search offers the create
          // hand-off itself.
          if (onLoad) {
            results.innerHTML = "";
            return;
          }
          results.innerHTML = data.create_url
            ? createHandoffHtml(data.create_url)
            : noMatchesHtml(query);
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; the form's drink_name fallback still resolves a typed name
        // on submit.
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
    const item = event.target.closest("[data-drink-id]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale results cannot reappear over it.
    runner.invalidate();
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
    runner.runNow(true);
  }
})();