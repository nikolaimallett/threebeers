/* The offline outbox's flush logic (design.md §5 sync rules, §6, §10).

   Runs under node:test against fake adapters — no browser, no network. The
   cases design.md §10 calls out explicitly: re-post, stuck, tombstone. */

import { test } from "node:test";
import assert from "node:assert/strict";

import { flushQueue } from "../../app/static/js/offline/outbox.js";

// --- helpers ------------------------------------------------------------------

const WHEN = "2026-01-01T00:00:00.000000+00:00";

function record(overrides = {}) {
  return {
    id: overrides.id ?? "rec-1",
    op: overrides.op ?? "checkin",
    payload: overrides.payload ?? {},
    created_at: overrides.created_at ?? WHEN,
    status: overrides.status ?? "pending",
    last_error: overrides.last_error ?? null,
  };
}

// Fake adapters that record every call. Each server call can be overridden
// with a function of the argument, so a test can make the first post fail and
// the retry succeed.
function fakeAdapters(overrides = {}) {
  const calls = {
    postCheckins: [],
    postDrink: [],
    postProducer: [],
    postPhoto: [],
    deleteCheckin: [],
  };
  const adapters = {
    postCheckins: async (batch) => {
      calls.postCheckins.push(batch);
      if (overrides.postCheckins) return overrides.postCheckins(batch);
      return { accepted: batch.map((body) => body.id), rejected: [] };
    },
    postDrink: async (rec) => {
      calls.postDrink.push(rec);
      if (overrides.postDrink) return overrides.postDrink(rec);
      return { ok: true };
    },
    postProducer: async (rec) => {
      calls.postProducer.push(rec);
      if (overrides.postProducer) return overrides.postProducer(rec);
      return { ok: true };
    },
    postPhoto: async (rec, photo) => {
      calls.postPhoto.push({ rec, photo });
      if (overrides.postPhoto) return overrides.postPhoto(rec, photo);
      return { ok: true };
    },
    deleteCheckin: async (rec) => {
      calls.deleteCheckin.push(rec);
      if (overrides.deleteCheckin) return overrides.deleteCheckin(rec);
      return { ok: true };
    },
  };
  return { adapters, calls };
}

// --- check-ins ----------------------------------------------------------------

test("an accepted check-in is sent", async () => {
  const { adapters, calls } = fakeAdapters();
  const rec = record({
    id: "c1",
    op: "checkin",
    payload: { drink_id: "d1", rating: 4, note: "good", venue: "home", created_at: WHEN },
  });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["c1"]);
  assert.deepEqual(result.stuck, []);
  assert.equal(calls.postCheckins.length, 1);
  assert.deepEqual(calls.postCheckins[0][0], {
    id: "c1",
    drink_id: "d1",
    rating: 4,
    note: "good",
    venue: "home",
    created_at: WHEN,
  });
});

test("consecutive check-ins ride one batch", async () => {
  const { adapters, calls } = fakeAdapters();
  const records = [
    record({ id: "c1", payload: { drink_id: "d1" } }),
    record({ id: "c2", payload: { drink_id: "d2" } }),
    record({ id: "c3", payload: { drink_id: "d3" } }),
  ];

  const result = await flushQueue(records, adapters);

  assert.equal(calls.postCheckins.length, 1);
  assert.deepEqual(
    calls.postCheckins[0].map((body) => body.id),
    ["c1", "c2", "c3"]
  );
  assert.deepEqual(result.sent, ["c1", "c2", "c3"]);
});

test("a check-in the server refuses is stuck with its error", async () => {
  const { adapters } = fakeAdapters({
    postCheckins: () => ({ accepted: [], rejected: [{ id: "c1", error: "That drink doesn't exist." }] }),
  });
  const rec = record({ id: "c1", payload: { drink_id: "nope" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.equal(result.stuck.length, 1);
  assert.equal(result.stuck[0].id, "c1");
  assert.equal(result.stuck[0].status, "stuck");
  assert.equal(result.stuck[0].last_error, "That drink doesn't exist.");
});

test("a partial batch sends the accepted and sticks the refused", async () => {
  const { adapters } = fakeAdapters({
    postCheckins: (batch) => ({
      accepted: batch.filter((body) => body.drink_id !== "bad").map((body) => body.id),
      rejected: batch
        .filter((body) => body.drink_id === "bad")
        .map((body) => ({ id: body.id, error: "That drink doesn't exist." })),
    }),
  });
  const records = [
    record({ id: "c1", payload: { drink_id: "d1" } }),
    record({ id: "c2", payload: { drink_id: "bad" } }),
  ];

  const result = await flushQueue(records, adapters);

  assert.deepEqual(result.sent, ["c1"]);
  assert.deepEqual(
    result.stuck.map((rec) => rec.id),
    ["c2"]
  );
});

// --- re-post (sync rule: re-post the drink, then the check-in) ----------------

test("a refused check-in re-posts its offline drink and is sent", async () => {
  // Realistic shape: the drink flushes first and fails, the check-in is then
  // refused for an unknown drink, and the recovery re-posts the drink (which
  // succeeds on the retry) before the check-in is accepted. The drink record
  // itself stays stuck this pass and self-corrects on the next flush.
  let drinkAttempts = 0;
  let checkinAttempts = 0;
  const { adapters } = fakeAdapters({
    postDrink: () => {
      drinkAttempts += 1;
      return drinkAttempts === 1 ? { ok: false, error: "transient" } : { ok: true };
    },
    postCheckins: () => {
      checkinAttempts += 1;
      return checkinAttempts === 1
        ? { accepted: [], rejected: [{ id: "c1", error: "That drink doesn't exist." }] }
        : { accepted: ["c1"], rejected: [] };
    },
  });
  const records = [
    record({ id: "d1", op: "drink", payload: { name: "Test Beer", producer_id: "p1" } }),
    record({ id: "c1", payload: { drink_id: "d1" } }),
  ];

  const result = await flushQueue(records, adapters);

  assert.deepEqual(result.sent, ["c1"]);
  assert.deepEqual(
    result.stuck.map((rec) => rec.id),
    ["d1"]
  );
  assert.equal(drinkAttempts, 2);
  assert.equal(checkinAttempts, 2);
});

test("a check-in re-posted after its drink uploads its photos", async () => {
  // The check-in is queued before its offline drink: the first post is
  // refused for the unknown drink, the recovery re-posts the drink (which
  // succeeds), and the accepted check-in must still get its photos up — and
  // the drink must not be posted a second time by the main loop.
  let drinkPosts = 0;
  let checkinAttempts = 0;
  const { adapters, calls } = fakeAdapters({
    postDrink: () => {
      drinkPosts += 1;
      return { ok: true };
    },
    postCheckins: () => {
      checkinAttempts += 1;
      return checkinAttempts === 1
        ? { accepted: [], rejected: [{ id: "c1", error: "That drink doesn't exist." }] }
        : { accepted: ["c1"], rejected: [] };
    },
  });
  const records = [
    record({
      id: "c1",
      payload: {
        drink_id: "d1",
        photos: [{ id: "ph1", name: "a.jpg", type: "image/jpeg", bytes: "..." }],
      },
    }),
    record({ id: "d1", op: "drink", payload: { name: "Test Beer", producer_id: "p1" } }),
  ];

  const result = await flushQueue(records, adapters);

  assert.deepEqual(result.sent, ["c1", "d1"]);
  assert.deepEqual(result.stuck, []);
  assert.deepEqual(
    calls.postPhoto.map((call) => call.photo.id),
    ["ph1"]
  );
  assert.equal(drinkPosts, 1);
});

test("a check-in re-posted after its drink is stuck when its photos fail", async () => {
  // The check-in lands server-side but a photo will not upload: it stays
  // stuck (the drink itself flushed), and the next flush re-posts the
  // check-in as a no-op and retries the photos.
  let checkinAttempts = 0;
  const { adapters } = fakeAdapters({
    postCheckins: () => {
      checkinAttempts += 1;
      return checkinAttempts === 1
        ? { accepted: [], rejected: [{ id: "c1", error: "That drink doesn't exist." }] }
        : { accepted: ["c1"], rejected: [] };
    },
    postPhoto: () => ({ ok: false, error: "Photos must be 10 MB or smaller." }),
  });
  const records = [
    record({
      id: "c1",
      payload: { drink_id: "d1", photos: [{ id: "ph1", name: "a.jpg" }] },
    }),
    record({ id: "d1", op: "drink", payload: { name: "Test Beer", producer_id: "p1" } }),
  ];

  const result = await flushQueue(records, adapters);

  assert.deepEqual(result.sent, ["d1"]);
  assert.equal(result.stuck.length, 1);
  assert.equal(result.stuck[0].id, "c1");
  assert.equal(result.stuck[0].last_error, "Photos must be 10 MB or smaller.");
});

test("a check-in with no offline drink to re-post is stuck", async () => {
  const { adapters } = fakeAdapters({
    postCheckins: () => ({ accepted: [], rejected: [{ id: "c1", error: "That drink doesn't exist." }] }),
  });
  const rec = record({ id: "c1", payload: { drink_id: "d1" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.equal(result.stuck.length, 1);
});

// --- photos -------------------------------------------------------------------

test("photos upload after their check-in is accepted", async () => {
  const { adapters, calls } = fakeAdapters();
  const rec = record({
    id: "c1",
    payload: {
      drink_id: "d1",
      photos: [
        { id: "ph1", name: "a.jpg", type: "image/jpeg", bytes: "..." },
        { id: "ph2", name: "b.jpg", type: "image/jpeg", bytes: "..." },
      ],
    },
  });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["c1"]);
  assert.deepEqual(
    calls.postPhoto.map((call) => call.photo.id),
    ["ph1", "ph2"]
  );
  assert.equal(calls.postPhoto[0].rec.id, "c1");
});

test("a check-in whose photo will not upload is stuck", async () => {
  const { adapters } = fakeAdapters({
    postPhoto: () => ({ ok: false, error: "Photos must be 10 MB or smaller." }),
  });
  const rec = record({
    id: "c1",
    payload: { drink_id: "d1", photos: [{ id: "ph1", name: "a.jpg" }] },
  });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.equal(result.stuck.length, 1);
  assert.equal(result.stuck[0].last_error, "Photos must be 10 MB or smaller.");
});

// --- catalog rows -------------------------------------------------------------

test("an offline drink is posted and sent", async () => {
  const { adapters, calls } = fakeAdapters();
  const rec = record({
    id: "d1",
    op: "drink",
    payload: { name: "Test Beer", producer_id: "p1", category: "beer" },
  });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["d1"]);
  assert.equal(calls.postDrink.length, 1);
  assert.equal(calls.postProducer.length, 0);
});

test("an offline producer is posted and sent", async () => {
  const { adapters, calls } = fakeAdapters();
  const rec = record({ id: "p1", op: "producer", payload: { name: "Test Brewery", kind: "brewery" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["p1"]);
  assert.equal(calls.postProducer.length, 1);
  assert.equal(calls.postDrink.length, 0);
});

test("a refused drink is stuck with its error", async () => {
  const { adapters } = fakeAdapters({
    postDrink: () => ({ ok: false, error: "A drink with this name already exists for this producer." }),
  });
  const rec = record({ id: "d1", op: "drink", payload: { name: "Test Beer", producer_id: "p1" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.equal(result.stuck.length, 1);
  assert.equal(result.stuck[0].last_error, "A drink with this name already exists for this producer.");
});

// --- tombstone (delete) -------------------------------------------------------

test("a queued delete tombstones its check-in and is sent", async () => {
  const { adapters, calls } = fakeAdapters();
  const rec = record({ id: "del-1", op: "delete", payload: { checkin_id: "c1" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["del-1"]);
  assert.deepEqual(result.stuck, []);
  assert.equal(calls.deleteCheckin.length, 1);
  assert.equal(calls.deleteCheckin[0].id, "del-1");
});

test("a delete that cannot be done is stuck", async () => {
  const { adapters } = fakeAdapters({
    deleteCheckin: () => ({ ok: false, error: "You can only delete your own check-ins." }),
  });
  const rec = record({ id: "del-1", op: "delete", payload: { checkin_id: "c1" } });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.equal(result.stuck.length, 1);
  assert.equal(result.stuck[0].last_error, "You can only delete your own check-ins.");
});

// --- never drop ---------------------------------------------------------------

test("an op this build does not know is left pending, never dropped", async () => {
  const { adapters } = fakeAdapters();
  const rec = record({ id: "x1", op: "something-new", payload: {} });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, []);
  assert.deepEqual(result.stuck, []);
});

test("a previously stuck record is retried and can now succeed", async () => {
  const { adapters } = fakeAdapters();
  const rec = record({
    id: "c1",
    status: "stuck",
    last_error: "transient",
    payload: { drink_id: "d1" },
  });

  const result = await flushQueue([rec], adapters);

  assert.deepEqual(result.sent, ["c1"]);
  assert.deepEqual(result.stuck, []);
});