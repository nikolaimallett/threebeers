// Tag typeahead for the drink form (flows.md: create drink). Tags are
// comma-separated free text; as a tag is typed, existing tags whose names
// contain it are suggested — the local offline catalog first (it answers at
// once, online or not), then the server when online. Picking a suggestion
// completes the tag being typed. A typed name that matches nothing is still
// accepted: the server resolves it to a new tag on submit. Enhancement only
// — the form works with JS disabled.
(function () {
  const search = document.getElementById("tags-search");
  const suggestions = document.getElementById("tag-suggestions");
  if (!search || !suggestions) {
    return;
  }

  let timer = null;
  let sequence = 0;

  // The tag being typed: the text after the last comma.
  function currentToken() {
    const value = search.value;
    const comma = value.lastIndexOf(",");
    return (comma === -1 ? value : value.slice(comma + 1)).trim();
  }

  // The local catalog answers through the worker, online or not; it is absent
  // on a first run before any snapshot has arrived, and a failed search must
  // not take the typeahead down with it. A half-updated shell can carry an old
  // catalog.js without this picker's method — the guard checks the method
  // itself, so a missing one means no local rows, not a dead search.
  function localSearch(query) {
    if (
      !window.catalog ||
      typeof window.catalog.searchTags !== "function" ||
      !window.catalog.isReady()
    ) {
      return Promise.resolve([]);
    }
    return window.catalog.searchTags(query).catch(function () {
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

  // The same markup the server's suggestion partial renders, so a pick
  // behaves identically wherever the row came from.
  function pickHtml(rows) {
    if (!rows.length) {
      return "";
    }
    const items = rows
      .map(function (row) {
        return (
          '<li><button type="button" data-tag-name="' +
          escapeHtml(row.name) +
          '">' +
          escapeHtml(row.name) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  // Merge local and server suggestions: local first, one entry per name.
  function mergeSuggestions(localHtml, serverHtml) {
    const parser = new DOMParser();
    const localDoc = parser.parseFromString("<body>" + localHtml + "</body>", "text/html");
    const serverDoc = parser.parseFromString("<body>" + serverHtml + "</body>", "text/html");
    const seen = {};
    const items = [];
    [localDoc, serverDoc].forEach(function (doc) {
      doc.querySelectorAll("li").forEach(function (item) {
        const button = item.querySelector("[data-tag-name]");
        const name = button && button.getAttribute("data-tag-name");
        const key = name ? name.toLowerCase() : "";
        if (!name || seen[key]) {
          return;
        }
        seen[key] = true;
        items.push(item.outerHTML);
      });
    });
    return items.length ? '<ul class="pick-results">' + items.join("") + "</ul>" : "";
  }

  function searchCatalog() {
    const query = currentToken();
    sequence += 1;
    const requested = sequence;
    if (!query) {
      suggestions.innerHTML = "";
      return;
    }

    // The local catalog answers through the worker (asynchronously); the
    // server may add more when online.
    const localRows = localSearch(query);

    if (!navigator.onLine) {
      localRows.then(function (rows) {
        if (requested === sequence) {
          suggestions.innerHTML = pickHtml(rows);
        }
      });
      return;
    }

    // Show the local rows when they arrive; the server may add more.
    localRows.then(function (rows) {
      const local = pickHtml(rows);
      if (requested === sequence && local) {
        suggestions.innerHTML = local;
      }
    });

    fetch("/tags/pick?q=" + encodeURIComponent(query))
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
            suggestions.innerHTML = mergeSuggestions(pickHtml(rows), html);
          }
        });
      })
      .catch(function () {
        // The server is unreachable or refused: the local rows (if any)
        // stand; a typed name still resolves on submit.
        if (requested === sequence) {
          localRows.then(function (rows) {
            if (requested === sequence) {
              suggestions.innerHTML = pickHtml(rows);
            }
          });
        }
      });
  }

  search.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(searchCatalog, 300);
  });

  suggestions.addEventListener("click", function (event) {
    const item = event.target.closest("[data-tag-name]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale suggestions cannot reappear over it.
    clearTimeout(timer);
    sequence += 1;
    // Complete the tag being typed and open a comma for the next one.
    const value = search.value;
    const comma = value.lastIndexOf(",");
    const prefix = comma === -1 ? "" : value.slice(0, comma + 1) + " ";
    search.value = prefix + item.getAttribute("data-tag-name") + ", ";
    suggestions.innerHTML = "";
    search.focus();
  });
})();