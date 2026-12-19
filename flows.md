# Flows: threebeers

This doc elaborates `design.md` at the screen level — entry points, fields, validation, and
error/empty/permission states — for every user-facing flow. `design.md` remains the contract
(§4 data model, §5 API, §6 offline); this file cross-references it and adds the product detail.

Conventions used throughout:

- **Privacy stance:** the catalog is public; everything about people requires an account. See the
  [Privacy model](#privacy-model) section.
- **Milestone tags** `(M1)`…`(M5)` say when a flow lands. M5 (barcode + external sources) is the
  only milestone not yet flowed out in detail; it is sketched under [M5 sketch](#m5-sketch).
- Every flow that writes data is CSRF-protected (§10).
- "Offline" variants refer to the outbox contract in `design.md` §6.

Flow list:

| Cluster | Flows |
|---|---|
| Auth & account (M1) | signup · login/logout/session · first-run · account settings · admin area |
| Core loop (M1) | check-in · create drink · create producer · search · drink detail · producer detail · check-in detail · timeline · profile |
| Community (M4) | follow/unfollow · admin merge · Untappd import |
| PWA (M2) | install prompt |
| Cross-cutting | privacy model · error & edge states |

---

## Auth & account (M1)

### Signup (M1)

**Entry:** `GET /signup` — from the login page ("Create an account") or directly. Signup is open by
default (§7 `THREEBEERS_ALLOW_SIGNUP` can close it, but the default is open).

**Happy path:**

1. Render the form: **username** (required), **password** (required), **display name** (optional).
2. Submit — form POST, CSRF-protected.
3. Server validates: username 3–32 chars `[a-z0-9_]`, stored lowercased and unique; password ≥ 8
   chars.
4. Create the user (argon2id hash). The first signup is **not** an admin; admin identity comes only
   from `THREEBEERS_ADMIN_USER` (§7).
5. Open a session and log the user in (auto-login after signup).
6. Redirect to `/` — the first-run state.

**Variants:**

- **Error:** username taken → inline "that username is taken"; other validation error → re-render
  preserving the username; CSRF failure → 400.
- **Permission:** if `THREEBEERS_ALLOW_SIGNUP` is off, the page shows "signup is closed."

**Exit:** logged in, on the timeline.

### Login (M1)

**Entry:** `GET /login`.

**Happy path:**

1. Render the form: **username**, **password**.
2. Submit — CSRF-protected.
3. Look up the user (case-insensitive username), verify the argon2 hash.
4. Success → regenerate the session id (session-fixation protection), set the cookie
   (`HttpOnly` / `Secure` / `SameSite=Lax`), redirect to `/` or the page the user was bounced from.
5. Failure → "Invalid username or password." — never reveal *which* was wrong.

**Variants:**

- **Permission:** already logged in → redirect to `/`.
- **Error:** CSRF failure → 400.
- **Throttle:** repeated misses block the username — the form answers "Too
  many attempts. Try again later." until the window rolls past them. The
  counters are per username and in-process (a restart clears them, which only
  loosens the throttle); every username misses alike, existing or not, so the
  answer reveals nothing about which usernames exist. There is no per-IP
  counter: behind the TLS proxy every request carries the proxy's address, so
  a per-IP limit would lock out the whole instance.

**Exit:** logged in.

**Notes:**

- The bounce-back target (`next`) only accepts single-slash relative paths; absolute or
  protocol-relative values fall back to `/` (open-redirect protection).

### Logout (M1)

**Entry:** logout control in the nav → `POST /logout` (CSRF).

Invalidate the session row, clear the cookie, redirect to `/login`.

**Exit:** logged out.

### Session & cookies (cross-cutting)

- **Storage:** server-side `sessions` table in SQLite (`design.md` §4). Logout and user-deletion
  truly invalidate; expired rows are cleaned lazily — no background task.
- **Lifetime:** 30-day sliding window; the cookie refreshes on activity.
- **Cookie flags:** `HttpOnly`, `Secure`, `SameSite=Lax`. Regenerate the session id on login.
- **No email in v1** → no email verification, and **no self-serve password reset**. Recovery is
  admin-only (see [Admin area](#admin-area-m1)).

### First-run / onboarding (M1)

**Entry:** right after signup, on a fresh instance.

**Happy path:**

1. Empty timeline → welcome + primary CTA **"Log your first drink."**
2. The catalog is also empty on a fresh instance, so search returns nothing.
3. The CTA opens the check-in form → no results → offered **"Create this drink."**
4. The user creates a producer + drink, completes the check-in.
5. The timeline now shows their first check-in; empty states retire.

**Variants:**

- **Empty:** empty timeline with an existing account → same CTA.
- There is **no onboarding wizard** — empty states + CTAs only.

**Exit:** first check-in logged.

### Account settings (M1)

**Entry:** settings link in the nav/header (or from your own profile).

**Sections:**

1. **Profile** — display name (editable).
2. **Security** — change password (current password + new password).

**Happy path:**

1. Open settings.
2. Change display name → save.
3. Change password → current + new → save.

**Variants:**

- **Error:** validation error → inline error, form preserved; wrong current password → error;
  CSRF failure → reject.

**Exit:** settings saved.

**Notes:**

- **Username is fixed at signup** — only the display name is editable. This avoids uniqueness
  re-checks, broken references, and username-change edge cases.
- **Account deletion is not self-serve in v1** — it is admin-mediated via the [Admin area](#admin-area-m1).
  This sidesteps the hard-vs-soft-delete problem: drinks/producers are shared catalog rows that must
  survive a user's departure.
- Saving redirects back to the settings page with a confirmation banner (`?saved=profile|password`);
  the parameter is allowlisted.
- Changing the password deletes the user's **other** sessions — the current one survives.

### Admin area (M1)

**Entry:** `/admin` — admin-only. Logged-out visitors are redirected to `/login`; logged-in non-admins
get a 403.

**Features:**

1. **User list** — all users (username · display name · created · admin flag).
2. **Reset password** — pick a user, set a new password (the user keeps their account).
3. **Delete account** — pick a user, confirm, delete.

**Happy path:**

1. Admin is logged in → opens `/admin`.
2. Sees the user list.
3. Reset a password → set new password → confirm.
4. Delete an account → confirm → user removed.

**Variants:**

- **Permission:** logged-in non-admin → 403; not logged in → redirect to `/login`.
- **Error:** CSRF failure → reject.

**Exit:** admin action done, back on the user list.

**Notes:**

- **Admin identity** is an `is_admin` column on `users` (`design.md` §4). `THREEBEERS_ADMIN_USER`
  bootstraps the first admin by setting it; additional admins are promoted through the admin area
  (`POST /admin/users/{id}/promote`, `design.md` §5). While signup is open the bootstrap name is
  first-come-first-served: whoever signs up with it first becomes admin — the server warns at
  startup while the name is unclaimed (`design.md` §7).
- **Deleted accounts keep their check-ins, anonymized** — check-ins render under a "deleted user"
  placeholder with no profile link. History and drink stats survive. See [Privacy model](#privacy-model).
- Promotion is additive — there is no demote in v1.
- Deletion goes through a **confirmation page** (`GET /admin/users/{id}/delete`), and
  **self-deletion is blocked** — an instance shouldn't lose its admin by accident.
- Resetting a user's password **kills all of the target's sessions** — they log in again.
- Actions redirect back to the user list with a confirmation banner
  (`?saved=password|promote|delete`).

---

## Core loop (M1)

### Check-in (M1)

**Entry points:** "Log a drink" on the timeline or your profile · "log this" from a search result or
a drink page · the first-run CTA.

**Happy path:**

1. Open the check-in form. Fields:
   - **Drink** (required) — searchable combobox with JS; a plain text input with JS disabled.
   - **Rating** (optional) — plain number field, `step=0.5`, empty = no rating. Range 0–5 in 0.5
     steps; **0 is the valid floor** (0 = "didn't like it"). Stored doubled as an integer 0–10
     (`design.md` §4). Shown as a **number** (e.g. "3.5") — no star widget, works with JS disabled.
   - **Note** (optional) — free text.
   - **Venue** (optional) — free text with a typeahead: the venues logged
     before are suggested as it is typed (the person's own only, most recent
     first); any name is still accepted. The suggestions need the server —
     offline, the field works as plain text.
2. Drink picker: type → search the **local catalog (FTS5)** first, then **(if online) the server**;
   merge results, **local wins on id**. Pick a drink, or choose **"Create this drink"** when nothing
   matches. **No-JS:** the picker degrades to a plain text input; on submit the server resolves the
   typed name to an existing drink, returning the form with an inline error if it doesn't match
   uniquely.
3. Set rating, add note/venue.
4. Submit.
   - **Online** → `POST /checkins/new` (HTML form) or `POST /api/checkins` (PWA batch); the check-in
     appears on the timeline.
   - **Offline** → queued in the outbox, "queued — will sync when connected" banner. Never silently
     drop.
5. Return to the timeline with the new check-in at the top.

**Variants:**

- **Error:** drink not found → offer **"Create this drink"** inline (jumps to the drink-creation
  flow, then returns here with the drink filled in); a drink error that keeps the typed name comes
  back searching it once, so the right drink is a click away; validation error (e.g. empty drink) →
  inline error, form preserved.
- **Offline:** outbox + "queued" banner; flushes on reconnect (`design.md` §6).

**Exit:** timeline showing the new check-in (or a "queued" indicator).

**Notes:**
- The rating is planned to become a slider (especially on mobile) — a deferred decision that
  revisits the "shown as a number" line above. See [Deferred decisions](#deferred-decisions).

### Create drink (M1)

**Entry:** "Create this drink" from the check-in flow · "add a drink" from the drinks index / search.

**Happy path:**

1. Open the drink form: **name** (required), **producer** (required), **category** (required),
   style / tags / ABV / vintage / notes (optional).
2. **Dedupe check:** look for an existing active drink with the same `(producer, name_norm)`. If
   found → surface **"this already exists — use it instead?"** and offer to jump straight to
   check-in with that drink. The dedupe check is centralized in one routine so a barcode criterion can
   be added later without rework (M5).
3. Producer: a search picker — type → search the **local catalog (FTS5)** first, then **(if
   online) the server**; merge results, **local wins on id**. Pick one, or **"create a new
   producer"** (jumps to producer creation, returns here filled in). **No-JS:** the picker
   degrades to a plain text input; on submit the server resolves the typed name — producer names
   are deduped, so a name matches at most one producer.
4. Tags: comma-separated free text with a typeahead — as a tag is typed, existing tags whose names
   contain it are suggested (**local catalog** first, then **the server** if online); picking a
   suggestion completes it. A typed name that matches nothing is still accepted: it becomes a new
   tag, deduped case-insensitively on the server.
5. Submit → drink created (`name_norm` computed) → return to check-in with the drink filled in (or
   the drink page).

**Variants:**

- **Error:** duplicate found → use-instead prompt; producer name matches nothing → inline error,
  form preserved; validation error → form preserved.

**Exit:** back in the check-in flow (drink filled), or on the new drink's page.

### Create producer (M1)

**Entry:** "create a new producer" from drink creation · "add a producer" from the producers index.

**Happy path:**

1. Open the producer form: **name** (required), **kind** (required: brewery/cidery/winery/meadery/
   distillery/popmaker/other), location / notes (optional).
2. Submit → producer created (`name_norm` computed) → return to drink creation filled in (or the
   producer page).

**Variants:**

- **Error:** duplicate found → use-instead prompt; validation error → form preserved.

**Exit:** back in drink creation (producer filled), or on the new producer's page.

### Edit drink / producer (0.5)

**Entry:** "Edit" on a drink or producer page (logged in). The catalog is shared, so any logged-in
user can edit a row.

**Happy path:**

1. Open the edit form: the same fields as creation, pre-filled with the row's values. A drink's
   producer is shown, not changed.
2. Submit → the row is updated (`name_norm` recomputed, `updated_at` stamped) → back to the row's
   page. The edit propagates: the watermark moves and the changes delta carries it — and the
   drink's tags — to other devices (design.md §5).

**Variants:**

- **Error:** a rename colliding with another row → inline error, form preserved (the dedupe check
  excludes the row being edited); validation error → form preserved.
- **Merged:** editing a merged row is refused — it has been replaced, not edited.
- **Offline:** the edit queues in the outbox and flushes when connected (design.md §6).

**Exit:** on the edited row's page; offline, on the timeline with the edit queued.

### Search (M1)

**Engine (shared by every surface):** FTS5 over two indexes — **drinks** (name, producer name, style)
and **producers** (name) — plus a normalized-substring **LIKE** fallback if FTS5 fails to initialize
(`design.md` §6). FTS matches each typed token as a **prefix** query — "mill" finds "Miller Lite" —
so partial names work.

**Surface 1 — search page** (`GET /search?q=&category=&tag=`), server-rendered:

**Entry:** search bar in the header (every page) · drinks index.

**Happy path:**

1. Type a query; optionally pick a **category** and/or a **tag**.
2. Submit → `GET /search?q=<query>&category=<category>&tag=<tag>`. It's a plain GET form (works with JS
   disabled); HTMX layers debounced partial updates on top when JS is on.
3. Server runs the FTS5 query, ranked by **bm25** relevance.
4. Render results in two sections — **Drinks** and **Producers**. The category filter applies to
   **drinks only** (producers have no category); the tag filter narrows the drink results to drinks
   carrying the tag — and a name that matches no tag narrows them to nothing, where an unknown
   category is ignored.
5. Tap a result → drink page or producer page.

**Surface 2 — check-in drink picker** (covered under [Check-in](#check-in-m1)): local FTS5 first,
then server if online, merge with local-wins-on-id. Same engine, different shell.

**Surface 3 — drink form producer picker** (covered under [Create drink](#create-drink-m1)): local
FTS5 first, then server if online, merge with local-wins-on-id. Same engine, different shell.

**Variants:**

- **Empty:** no results → empty state + **"can't find it? add a drink"** CTA (jumps to drink
  creation); empty query → don't search, show a prompt.
- **Error:** FTS5 init failure → LIKE fallback.
- **Offline:** the search page queries the **local catalog** (SQLite-WASM) when offline.

**Caching:** `catalog.db` is the offline cache — the full drinks + producers catalog with FTS5, built
server-side and kept current via `/api/snapshot` + `/api/changes`. Drinks and producers **other
people** added are searchable offline too, not just your own. When *you* create a drink or producer
**offline**, it is **inserted into the local catalog on creation** so it's findable before it ever
syncs; the later sync reconciles by the same client-generated id (an upsert, no conflict).

**Exit:** drink detail or producer detail.

### Drink detail (M1)

**Entry:** tap a drink from search · from a check-in on the timeline · from a producer page · a
slug URL — `/drinks/miller-high-life` or `/producers/miller-brewing/miller-high-life`.

**Happy path:**

1. Header: drink name · producer (link) · category · style · ABV · vintage (if set) · tags (if
   any — each links to the tag-filtered catalog) · notes.
2. **Stats line:** check-in count + average rating (if any).
3. Check-in list, newest first: user · rating · note · venue · time. Capped, with **"load
   more."**
4. **"Log a drink"** CTA → check-in form with this drink pre-filled.
5. If merged: **"this drink was merged into [X]"** banner + link.

**Variants:**

- **Empty:** no check-ins → empty state + CTA.
- **Offline:** cached page (stale-while-revalidate).
- **Permission:** the check-in list is login-gated; a logged-out visitor sees the header + stats and a
  "log in to see check-ins" note. See [Privacy model](#privacy-model).
- **Ambiguous slug:** two producers share the drink name → redirect to the search page with the
  name; the user picks.
- **Merged:** a slug URL for a merged drink or producer 404s; the M4 merge tool owes slug redirects
  to the merge targets.

**Exit:** tap a check-in → [check-in detail](#check-in-detail-m1) · tap "Log a drink" → check-in.

### Producer detail (M1)

**Entry:** tap a producer from search · from a drink page · a slug URL — `/producers/miller-brewing`.

**Happy path:**

1. Header: producer name · kind · location · notes.
2. **Stats line:** average rating + rated check-in count (if any), pooled over the producer's
   live drinks.
3. List of that producer's drinks (name · category · style).
4. **"Add a drink"** CTA → drink creation with this producer pre-filled.

**Variants:**

- **Empty:** no drinks → empty state + CTA.

**Exit:** tap a drink → [drink detail](#drink-detail-m1).

### Tags page (0.5)

**Entry:** "Tags" in the header nav.

**Happy path:**

1. Every tag with its count of live drinks, most-used first — the catalog sliced by taste.
2. Tap a tag → the drinks index filtered by it: the page names the active tag, offers a clear
   link, and lists the drinks carrying it.

**Variants:**

- **Empty:** no tags yet → empty state + "add a drink" CTA (the drink form is where tags are born).
- **Stale name:** a `?tag=` value that matches no tag shows the empty list, not the full one —
  the filter is honest about itself.

**Exit:** the tag-filtered drinks index.

### Check-in detail (M1)

**Entry:** tap a check-in from the drink detail page · from the timeline · from a profile.

**Happy path:**

1. Show the check-in: **drink** (link) · **user** (link) · rating · note · venue · time.
2. If it's **your own** check-in: **"delete"** action (soft-delete → tombstone).

**Variants:**

- **Error:** check-in not found → plain 404 page.
- **Offline:** cached page (stale-while-revalidate).
- **Permission:** only the owner sees the delete action.

**Exit:** tap a drink → drink detail · tap a user → profile.

### Timeline (M1)

**Entry:** `GET /` — the home page after login.

**Happy path:**

1. Show a feed of check-ins, newest first. **In M1 this is self-only** (follows don't exist yet);
   M4 widens it to **followed users + self**.
2. Each entry: user (link) · drink (link) · rating · note · venue · time.
3. Tap an entry → check-in detail · tap a user → profile · tap a drink → drink detail.
4. **"Log a drink"** CTA.

**Variants:**

- **Empty:** empty feed → first-run state + "log your first drink" CTA.
- **Tag filter:** `/?tag=` narrows the feed to check-ins whose drink carries the tag — the page
  shows the active tag with a clear link, and "load more" carries the filter. A name that matches
  no tag → the filtered empty state.
- **Offline:** cached page (stale-while-revalidate); queued check-ins show a "queued" indicator.
- Pagination → "load more."

**Exit:** tap through to check-in / profile / drink detail.

### Profile (M1)

**Entry:** `GET /u/{username}` — profile. Tap a user from the timeline · check-in detail · search.

**Happy path:**

1. Show user info: **display name · username · member since**.
2. **Stats line:** check-in count + unique drinks count + a **GitHub-style activity grid**
   (check-in activity over time). The grid is **server-rendered** — a plain HTML/CSS grid of
   day-cells colored by check-in count — so pages work with JS disabled.
3. Show that user's check-ins (history), newest first. Capped, with **"load more."**
4. *[M4]* **Follow/unfollow** button.

**Variants:**

- **Error:** user not found → plain 404 page.
- **Empty:** no check-ins → empty state.
- **Offline:** cached page.
- **Permission:** profiles require login. See [Privacy model](#privacy-model).

**Exit:** tap a check-in → check-in detail · tap a drink → drink detail.

**Notes:**

- **Profile pics are generated algorithmically, custom-built** — no existing library. The exact
  algorithm is deferred and will be fleshed out separately; it's self-contained and won't disturb the
  rest of the model.

---

## Install prompt (M2)

**Entry:** every page, as a one-line bar under the header, until the app is
installed or the hint is dismissed.

**Happy path:**

1. A visitor who has neither installed nor dismissed the app sees the hint.
2. Android/desktop: the browser offers its install prompt and the hint shows an
   **Install** button that triggers it. iOS has no such event, so the hint
   instead spells out the steps: Share → Add to Home Screen (`design.md` §6).
3. **Not now** dismisses the hint for good; installing dismisses it too.

**Variants:**

- **Installed (standalone display mode):** the hint never shows.
- **Dismissed:** never shows again (remembered in the browser).
- **No JS:** the hint stays hidden; nothing changes.

---

## Community (M4)

### Follow / unfollow (M4)

**Entry:** the **Follow** button on a user's profile (also reachable from the timeline).

**Happy path:**

1. On a profile, tap **Follow** → row inserted into `follows (follower_id, followee_id)`
   (`design.md` §4).
2. Button flips to **Unfollow**.
3. The timeline (widened in M4) includes that user's check-ins.
4. Tap **Unfollow** → row removed; their check-ins leave your timeline.

**Variants:**

- **Permission:** following already → button shows **Unfollow**; your own profile → no Follow button;
  not logged in → no Follow button (or prompts to log in).

**Exit:** following / not following.

**Notes:**

- **Follows are online-only** — no offline queueing for follow actions (they're not part of the
  offline check-in loop).
- **Follower/following lists are login-only** — consistent with the privacy stance that profiles
  require an account.

### Admin merge (M4)

**Entry:** `/admin/merge` — admin-only (same `/admin` gate as the M1 admin area).

**Happy path:**

1. Admin opens the merge tool.
2. The tool surfaces an **auto-listed worklist** of **detected duplicates** — drinks sharing
   `(producer, name_norm)`, and separately producers sharing `name_norm`.
3. Admin picks a candidate pair and chooses the **survivor** (the one that stays active).
4. Admin confirms.
5. Merge: `merged.merged_into = survivor.id`, `merged.active = 0`. Check-ins keep pointing at the
   merged row; every read resolves through `merged_into` (single-hop).
6. Same for producers.

**Variants:**

- **Error:** survivor is itself already merged → **refuse** (single-hop rule).
- **Permission:** non-admin access → 403; CSRF failure → reject.

**Exit:** duplicate resolved; merged row hidden, reads point at the survivor.

**Notes:**

- The tool is **limited to detected duplicates** (same normalized name). This keeps it focused and
  prevents accidental merges of genuinely different drinks.

### Untappd import (M4)

**Entry:** account settings → "Import from Untappd."

**Context:** Untappd has **no public API** we can work with, so the app cannot fetch your history.
Instead the user exports their own data from Untappd and uploads the file here. Untappd offers the
export as **JSON or CSV**; a self-serve export appears to be gated behind Untappd Insider, with a
request route via their privacy page. The flow's instructions mention both paths.

**Happy path:**

1. Open the import page: **instructions** on getting an export from Untappd + an **upload form**.
2. Upload the file (JSON or CSV). The server validates it parses and shows a **preview**: N
   check-ins, M unique beers/breweries, date range.
3. Confirm → the server processes:
   - Per check-in: extract beer name, brewery, rating, comment, timestamp, venue (if present).
   - Match each beer through the **centralized dedupe routine**; unmatched → create producer + drink
     inline.
   - Insert check-ins with **original timestamps**, marked as imported.
4. Results summary: **X imported · Y drinks created · Z matched to existing · W skipped**.

**Variants:**

- **Error:** unparseable / wrong format → inline error, file preserved; rating outside our range or
  finer granularity → clamp/round to 0–5 in 0.5 steps.
- **Empty / repeat:** re-import → idempotent, already-imported rows are skipped, not duplicated.
- **Offline:** import is online-only.

**Exit:** imported history on the user's timeline/profile, each marked with a subtle **"imported"**
badge.

**Notes:**

- **Support both JSON and CSV** — JSON is richer (comments, etc.), CSV is a fallback.
- **Idempotency:** dedupe on Untappd's `checkin_id` when present, else on (timestamp + drink), so
  re-uploads don't duplicate.
- **Venue mapping:** Untappd venue → our venue field when present (concatenate name + city/state);
  coordinates are ignored.
- **Imported check-ins are public** like any other (privacy stance).

---

## Cross-cutting

### Privacy model

**Stance:** the catalog is public; everything about people requires an account. No private modes in
v1 — stated explicitly so the absence is a decision, not an oversight.

**Visibility matrix:**

| Surface | Logged out |
|---|---|
| Drink pages · producer pages · search | **Public** |
| Timeline · profiles · follower/following lists | Login required |
| Check-in list on drink pages · check-in detail | Login required |
| Check-in form · create drink/producer | Login required |
| Sessions · password hashes · outbox · admin | **Never** public |

**Not in v1 (explicit):** private accounts · block/mute · per-check-in visibility controls · email.

**Deletion:**

- Deleted check-in → tombstone ("this check-in was deleted"), drink stats recalculate.
- Deleted account → **keep check-ins, anonymize**: they render under a "deleted user" placeholder
  with no profile link. History and drink stats survive.

**Data leaving the instance (M5):** barcode lookup sends the barcode string to the external source —
no user-identifying data accompanies it. Noted here so it's a recorded stance, not a surprise.

**No telemetry:** the app phones home for nothing; the only outbound calls are the M5 barcode lookups
(and user-uploaded import files, which are not calls).

### Error & edge states

Consolidated catalog — flows reference this section instead of re-describing each state.

| State | Handling |
|---|---|
| Not found (drink / producer / user / check-in) | Plain **404 page** — no cutesy messages |
| Validation error | Inline error, form preserved (per flow) |
| Logged-out → login-required surface | Redirect to `/login`, **return to the original page after login** |
| Non-admin → `/admin` | **403** (logged in) · redirect to `/login` (logged out) |
| Delete/modify someone else's check-in | Denied — action hidden or rejected |
| CSRF failure | Reject (400) |
| Invalid login | "Invalid username or password" — never reveal which |
| Session expired | Redirect to `/login` |
| Logout without a session | Harmless redirect to `/login` |
| Offline check-in | Queue + "queued — will sync when connected" banner |
| Outbox item can't flush | Mark `stuck`, surface in UI, **never drop** |
| Server error | Friendly error page |
| Re-post an existing id | Idempotent no-op (`accepted`) |

**Notes:** after login you land back where you were bounced from · stuck outbox items surface as a
visible banner/list on the timeline (not a hidden log) · a 500 gets a plain friendly page, not a stack
trace.

---

## M5 sketch

*M5 (barcode + external sources) is deferred and not yet flowed out at screen level. Its shape, as
decided:*

- **Barcode scanning** (vendored JS lib) → pull in a drink → rate it, similar to Untappd.
- **External-source proxy** (server-side) — candidates to evaluate: Open Food Facts, TTB COLA,
  OpenBeerDB (OpenBreweryDB likely not a fit — brewery-oriented, not product-oriented). US-scoped is
  acceptable.
- **Provenance fields** on drinks/producers: `barcode`, `source`, `external_id` (`design.md` §4).
- **Barcode dedupe criterion** added to the centralized dedupe routine.
- **Deferrable without rewriting the model** — it's an additive layer (provenance columns + a proxy
  endpoint + a scan UI) on top of the existing model, **as long as the dedupe check is centralized in
  one routine now** so a barcode criterion is a one-place change later.

This sketch will be fleshed into full flows before M5 is built.

---

## Deferred decisions

Product notes kept for later. Each lands in the flow it belongs to when its turn comes; remove
the note then.

- **Check-in rating as a slider** (especially on mobile). The form currently shows the rating as
  a number and works with JS disabled ([Check-in](#check-in-m1); `design.md` §4). A slider
  collides with that line: a native range input posts without JS, but showing the live value
  needs JS. Revisit the contract when doing it.
- **Add buttons on the Drinks and Producers index pages.** The "add a drink" / "add a producer"
  links exist only in the empty state today; both pages should always offer creation.
- **Changing a drink's producer.** The edit form shows the producer; it does not change it. When
  it opens up: the form carries the producer, the update payload carries it, and the server re-runs
  the dedupe check scoped to the target producer (one active drink per producer + name). Offline
  needs no new machinery — the edit queues as its own op and the queue walks oldest-first, so a
  create always lands before a move of it, and the changes delta reconciles the local copy after
  the flush.