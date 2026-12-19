/* picker.js — the pieces the form pickers share (design.md §6).

   The check-in, producer, and tag pickers each search the local catalog and
   the server, merge the two, and render one list. This file carries the
   shared pieces: the HTML escape, the guarded local search, the merge (the
   earlier rows win on the key — local first, so the local catalog stands),
   and the debounced trigger whose answers arrive in order only. The pickers
   are enhancement only — every form works with JS disabled, and a picker
   whose pieces are missing stays out of the way rather than breaking the
   form. */

(function () {
  "use strict";

  function escapeHtml(value) {
    var entities = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (char) {
      return entities[char];
    });
  }

  // The local catalog answers through the worker, online or not; it is absent
  // on a first run before any snapshot has arrived, and a failed search must
  // not take the picker down with it. A half-updated shell can carry an old
  // catalog.js without the picker's method — the guard checks the method
  // itself, so a missing one means no local rows, not a dead search.
  function localSearch(method, query) {
    if (
      !window.catalog ||
      typeof window.catalog[method] !== "function" ||
      !window.catalog.isReady()
    ) {
      return Promise.resolve([]);
    }
    return window.catalog[method](query).catch(function () {
      return [];
    });
  }

  // Merge two result sets into one list: the earlier rows win on the key, so
  // the local catalog stands and the server adds what the local copy lacks
  // (design.md §6 — local wins on id). A row without a key is dropped.
  function mergeByKey(localRows, serverRows, keyOf) {
    var seen = {};
    var merged = [];
    [localRows, serverRows].forEach(function (rows) {
      rows.forEach(function (row) {
        var key = keyOf(row);
        if (!key || seen[key]) {
          return;
        }
        seen[key] = true;
        merged.push(row);
      });
    });
    return merged;
  }

  // A debounced trigger whose answers arrive in order only: every run is
  // numbered, an older number's answer is stale, and a pick (or a form
  // change) invalidates the run in flight so a late answer cannot reappear
  // over it. `work` receives the run number; `runNow` may carry one argument
  // through (the check-in picker's load-time search).
  function runLatest(work, delay) {
    var timer = null;
    var current = 0;
    function fire(argument) {
      current += 1;
      work(current, argument);
    }
    return {
      trigger: function () {
        clearTimeout(timer);
        timer = setTimeout(fire, delay);
      },
      runNow: function (argument) {
        clearTimeout(timer);
        fire(argument);
      },
      invalidate: function () {
        clearTimeout(timer);
        current += 1;
      },
      isCurrent: function (run) {
        return run === current;
      },
    };
  }

  window.picker = {
    escapeHtml: escapeHtml,
    localSearch: localSearch,
    mergeByKey: mergeByKey,
    runLatest: runLatest,
  };
})();