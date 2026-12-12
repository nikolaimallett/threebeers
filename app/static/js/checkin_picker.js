// Drink picker for the check-in form (flows.md: check-in). Debounced search
// against the server; picking a result sets the hidden drink_id. Without JS
// the form's plain drink_name text input is the fallback — this file is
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

  search.addEventListener("input", function () {
    // Editing invalidates a previous pick; the server falls back to
    // resolving drink_name.
    drinkId.value = "";
    clearTimeout(timer);
    timer = setTimeout(searchCatalog, 300);
  });

  function searchCatalog() {
    const query = search.value.trim();
    sequence += 1;
    const requested = sequence;
    if (!query) {
      results.innerHTML = "";
      return;
    }
    fetch("/checkins/pick?q=" + encodeURIComponent(query))
      .then(function (response) {
        return response.text();
      })
      .then(function (html) {
        // A newer keystroke may have won the race; only the latest result
        // may be shown.
        if (requested === sequence) {
          results.innerHTML = html;
        }
      });
  }

  results.addEventListener("click", function (event) {
    const item = event.target.closest("[data-drink-id]");
    if (!item) {
      return;
    }
    drinkId.value = item.getAttribute("data-drink-id");
    search.value = item.getAttribute("data-drink-name");
    results.innerHTML = "";
  });
})();