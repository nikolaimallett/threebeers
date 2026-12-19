// Venue suggestions for the check-in form (flows.md: check-in). As a venue
// is typed, the venues the person has logged before are suggested — the
// server answers with their own past venues, most recently used first. It
// suggests; the field still takes any name, and the suggestions are the only
// part that needs the server — offline, the field works as plain text.
// Enhancement only — the shared pieces live in picker.js.
(function () {
  const input = document.getElementById("venue-search");
  const suggestions = document.getElementById("venue-suggestions");
  if (!input || !suggestions || !window.picker) {
    return;
  }

  // The same markup the pickers render, so a suggestion behaves like a pick.
  function pickHtml(rows) {
    if (!rows.length) {
      return "";
    }
    const items = rows
      .map(function (name) {
        return (
          '<li><button type="button" data-venue-name="' +
          window.picker.escapeHtml(name) +
          '">' +
          window.picker.escapeHtml(name) +
          "</button></li>"
        );
      })
      .join("");
    return '<ul class="pick-results">' + items + "</ul>";
  }

  const runner = window.picker.runLatest(searchVenues, 300);

  input.addEventListener("input", function () {
    runner.trigger();
  });

  function searchVenues(run) {
    const query = input.value.trim();
    if (!query || !navigator.onLine) {
      // The list needs the server; offline, the field stands on its own.
      suggestions.innerHTML = "";
      return;
    }
    fetch("/checkins/venues?q=" + encodeURIComponent(query))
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
        suggestions.innerHTML = pickHtml(data.venues || []);
      })
      .catch(function () {
        // The server is unreachable or refused: the field stands on its own.
        if (!runner.isCurrent(run)) {
          return;
        }
        suggestions.innerHTML = "";
      });
  }

  suggestions.addEventListener("click", function (event) {
    const item = event.target.closest("[data-venue-name]");
    if (!item) {
      return;
    }
    // A pick ends the search: cancel the pending debounce and drop any
    // in-flight response, so stale suggestions cannot reappear over it.
    runner.invalidate();
    input.value = item.getAttribute("data-venue-name");
    suggestions.innerHTML = "";
    input.focus();
  });
})();