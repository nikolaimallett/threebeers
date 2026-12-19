// Tag typeahead for the drink form (flows.md: create drink). Tags are
// comma-separated free text; as a tag is typed, existing tags whose names
// contain it are suggested — the local offline catalog first (it answers at
// once, online or not), then the server when online. Picking a suggestion
// completes the tag being typed. A typed name that matches nothing is still
// accepted: the server resolves it to a new tag on submit. Enhancement only
// — the form works with JS disabled, and the shared pieces live in picker.js.
(function () {
  const search = document.getElementById("tags-search");
  const suggestions = document.getElementById("tag-suggestions");
  if (!search || !suggestions || !window.picker) {
    return;
  }

  // The tag being typed: the text after the last comma.
  function currentToken() {
    const value = search.value;
    const comma = value.lastIndexOf(",");
    return (comma === -1 ? value : value.slice(comma + 1)).trim();
  }

  // The same markup the server's suggestion rows carry, so a pick behaves
  // identically wherever the row came from.
  function pickHtml(rows) {
    if (!rows.length) {
      return "";
    }
    const items = rows
      .map(function (row) {
        return (
          '<li><button type="button" data-tag-name="' +
          window.picker.escapeHtml(row.name) +
          '">' +
          window.picker.escapeHtml(row.name) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // Merge local and server suggestions: local first, one entry per name.
  function mergeSuggestions(localRows, serverRows) {
    return window.picker.mergeByKey(localRows, serverRows, function (row) {
      return row.name ? row.name.toLowerCase() : "";
    });
  }

  const runner = window.picker.runLatest(searchCatalog, 300);

  function searchCatalog(run) {
    const query = currentToken();
    if (!query) {
      suggestions.innerHTML = "";
      return;
    }

    // The local catalog answers through the worker (asynchronously); the
    // server may add more when online.
    const localRows = window.picker.localSearch("searchTags", query);

    if (!navigator.onLine) {
      localRows.then(function (rows) {
        if (runner.isCurrent(run)) {
          suggestions.innerHTML = pickHtml(rows);
        }
      });
      return;
    }

    // Show the local rows when they arrive; the server may add more.
    localRows.then(function (rows) {
      const local = pickHtml(rows);
      if (runner.isCurrent(run) && local) {
        suggestions.innerHTML = local;
      }
    });

    fetch("/tags/pick?q=" + encodeURIComponent(query))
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
          suggestions.innerHTML = pickHtml(mergeSuggestions(rows, data.tags || []));
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; a typed name still resolves on submit.
        if (!runner.isCurrent(run)) {
          return;
        }
        localRows.then(function (rows) {
          if (runner.isCurrent(run)) {
            suggestions.innerHTML = pickHtml(rows);
          }
        });
      });
  }

  search.addEventListener("input", function () {
    runner.trigger();
  });

  suggestions.addEventListener("click", function (event) {
    const item = event.target.closest("[data-tag-name]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale suggestions cannot reappear over it.
    runner.invalidate();
    // Complete the tag being typed and open a comma for the next one.
    const value = search.value;
    const comma = value.lastIndexOf(",");
    const prefix = comma === -1 ? "" : value.slice(0, comma + 1) + " ";
    search.value = prefix + item.getAttribute("data-tag-name") + ", ";
    suggestions.innerHTML = "";
    search.focus();
  });
})();