/* outbox.js — the offline outbox's flush logic (design.md §5 sync rules, §6).

   Pure and dependency-free so it runs under node:test as well as the browser.
   It takes the queued records and a set of adapters — the browser glue wires
   these to fetch and IndexedDB — and decides what was sent and what is stuck.
   It never drops an item: anything that cannot flush comes back stuck.

   A queued record (design.md §6):
     { id, op, payload, created_at, status, last_error }
   op is 'checkin' | 'delete' | 'drink' | 'producer'. For checkin/drink/producer
   the record id IS the client-generated id the server stores the row under, so
   server responses map straight back to the record. For delete, payload
   names the check-in being tombstoned.

   The flush walks the queue oldest-first. Consecutive check-ins ride one
   batch; a drink or producer queued before a check-in that points at it has
   already flushed by the time the check-in is posted. A check-in the server
   refuses because its drink is unknown re-posts that drink once and retries;
   still failing, it is stuck. Photos upload after their check-in is accepted.

   Loaded as an ES module; nothing here touches the network or a database. */

// Post one record's catalog row (drink or producer). Resolves
// { ok, error }.
async function postCatalogRow(record, adapters) {
  return record.op === "drink"
    ? adapters.postDrink(record)
    : adapters.postProducer(record);
}

// The check-in body the batch endpoint expects (design.md §5).
function checkinBody(record) {
  const payload = record.payload || {};
  return {
    id: record.id,
    drink_id: payload.drink_id,
    rating: payload.rating,
    note: payload.note,
    venue: payload.venue,
    created_at: payload.created_at,
  };
}

// Upload a check-in's photos now that it exists (design.md §6: the check-in
// flushes first, then its photos). Resolves null on success or the first
// error message.
async function uploadPhotos(record, adapters) {
  const photos = (record.payload && record.payload.photos) || [];
  for (const photo of photos) {
    const result = await adapters.postPhoto(record, photo);
    if (!result || !result.ok) {
      return (result && result.error) || "the photo did not upload";
    }
  }
  return null;
}

// Sync rule (design.md §5) for a check-in the server refused: if an offline
// drink is queued for it, re-post that drink and retry the check-in once.
// Resolves true when the retry was accepted.
async function repostDrinkThenRetry(record, records, sentIds, adapters) {
  const drinkId = record.payload && record.payload.drink_id;
  if (!drinkId || sentIds.has(drinkId)) {
    // No offline drink for this check-in (or it already flushed): nothing to
    // re-post here, the refusal stands.
    return false;
  }
  const drinkRecord = records.find(
    (other) => other.op === "drink" && other.id === drinkId
  );
  if (!drinkRecord) {
    return false;
  }
  const drinkResult = await adapters.postDrink(drinkRecord);
  if (!drinkResult || !drinkResult.ok) {
    return false;
  }
  sentIds.add(drinkId);
  const retry = await adapters.postCheckins([checkinBody(record)]);
  return ((retry && retry.accepted) || []).includes(record.id);
}

// Settle one record: sent (remove) or stuck (keep, with the error).
function settle(result, record, sent, stuck, sentIds) {
  if (result && result.ok) {
    sent.push(record.id);
    sentIds.add(record.id);
  } else {
    stuck.push({
      ...record,
      status: "stuck",
      last_error: (result && result.error) || "it did not sync",
    });
  }
}

// The server has the check-in; its photos still have to arrive. Upload them
// and settle: a photo that will not upload keeps the record stuck, and the
// next flush re-posts the check-in (an idempotent no-op) and retries the
// photos, so nothing is dropped and nothing is duplicated.
async function settleCheckin(record, adapters, sent, stuck, sentIds) {
  const photoError = await uploadPhotos(record, adapters);
  if (photoError === null) {
    sent.push(record.id);
    sentIds.add(record.id);
  } else {
    stuck.push({ ...record, status: "stuck", last_error: photoError });
  }
}

// Post a run of consecutive check-ins as one batch and settle each.
async function flushCheckins(run, records, adapters, sent, stuck, sentIds) {
  const result = await adapters.postCheckins(run.map(checkinBody));
  const accepted = new Set((result && result.accepted) || []);
  const rejected = new Map();
  for (const item of (result && result.rejected) || []) {
    rejected.set(item.id, item.error);
  }
  for (const record of run) {
    if (accepted.has(record.id)) {
      await settleCheckin(record, adapters, sent, stuck, sentIds);
    } else {
      const error = rejected.get(record.id) || "the server did not accept it";
      if (await repostDrinkThenRetry(record, records, sentIds, adapters)) {
        // The re-posted drink landed and the check-in was accepted on the
        // retry — settle it exactly like a first-pass accept, photos and all.
        await settleCheckin(record, adapters, sent, stuck, sentIds);
      } else {
        stuck.push({ ...record, status: "stuck", last_error: error });
      }
    }
  }
}

/**
 * Flush the queue oldest-first. `records` are the not-yet-sent outbox records
 * (pending and previously stuck); `adapters` supplies the server calls.
 * Resolves { sent: [ids], stuck: [records] }: `sent` ids are removed from the
 * outbox, `stuck` records are kept and surfaced. Records for an op this build
 * does not know are left untouched (never dropped).
 */
export async function flushQueue(records, adapters) {
  const sent = [];
  const stuck = [];
  const sentIds = new Set();

  let index = 0;
  while (index < records.length) {
    const record = records[index];
    if (record.op === "checkin") {
      // Gather a run of consecutive check-ins to batch.
      const run = [];
      while (index < records.length && records[index].op === "checkin") {
        run.push(records[index]);
        index += 1;
      }
      await flushCheckins(run, records, adapters, sent, stuck, sentIds);
    } else if (record.op === "drink" || record.op === "producer") {
      if (sentIds.has(record.id)) {
        // A check-in's re-post already flushed this row; posting it again
        // would be a wasted round-trip, so settle it as sent without a post.
        sent.push(record.id);
        index += 1;
      } else {
        settle(await postCatalogRow(record, adapters), record, sent, stuck, sentIds);
        index += 1;
      }
    } else if (record.op === "delete") {
      settle(await adapters.deleteCheckin(record), record, sent, stuck, sentIds);
      index += 1;
    } else {
      // An op this build does not know: leave it pending, never drop it.
      index += 1;
    }
  }

  return { sent, stuck };
}