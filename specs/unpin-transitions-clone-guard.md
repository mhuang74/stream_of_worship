# Plan: unpin hbWf's unused Generated Transition and lock the clone isolation invariant

Slug: `unpin-transitions-clone-guard`

Replaces this repo's earlier draft of this runbook (`unpin_transitions_dupe_songset.md`),
which deleted the smoke Songsets **before** running the borrowed-reference gate and
counted 2 borrowed boundary pins where the live dry run reports 3. That draft never
reached `main`.

## Context

Songset `hbWfCccGxN_JLQGBEqmdu` ("Small Group Morning Fortress", user 15), Junction 1
(`pHRmxfMIYrOwUX0Go7PrZ`, "Here I Bow" → "Here for You"), has exactly two retained
ready versions:

| role | job | take | created |
|---|---|---|---|
| in use by hbWf item 0 | `d6983f22-dc62-4170-8f72-5480ab6f7000` | `201fe6b2-bb25-400d-bd29-bdd84f5a4ba8` | 2026-12-03 15:50 |
| unused, delete refused | `7bc199dd-2ebf-4b05-8076-d84cf9d5a6f8` | `467bbca3-20aa-403a-b37c-327180b16cb9` | 2026-11-27 12:13 |

`deleteReadyVersion` refuses while any `songset_items.glue_active_take_id` row anywhere
references the take (`delivery/webapp/src/lib/glue/jobs.ts`). The unused take is pinned
only by item `-D06canUS_5L_HRTsjSch` in the pre-fix smoke clone
`t8KyKEhBgDu5v6FMyu0j-` ("Async Glue release smoke"). Two smoke clones hold all of
user 15's borrowed references: **3 borrowed junction pins and 3 borrowed boundary
configs** (the earlier draft said 2 boundary pins; the repair script counts 3 targets).
Commit `94f2cd15` already makes duplicates start with generated audio off and adds
same-Songset job checks to take selection; the database still contains the pre-fix
clones. Deleting the two smoke clones removes every borrowed reference, after which the
unused version can be deleted through the UI.

Intended end state:

1. Both smoke clones are gone, the unused take is purged, the in-use take and hbWf's item
   pin are untouched.
2. `repair-borrowed-takes.ts` dry run reports `0/0` for all users.
3. A regression test locks the clone-clearing write shape; an end-to-end clone check
   proves a clone cannot see or select the source's Generated Transitions.

### Corrections to the earlier draft

- It deleted both Songsets **before** running the borrowed-reference gate. This plan runs
  every read-only gate first and aborts before any destructive action if reality differs.
- It checked only `467bbca3`; its boundary scan was user-15-scoped and text-based. This plan
  checks every take produced by the smoke clones, uses structured JSONB predicates, and
  checks item pins globally (the delete guard's item scan is global).
- It did not check render-job references. `467bbca3` is referenced by completed render
  `JVHpfHI4KWAsFfzHFxUAo`; this plan requires that reference to be terminal (completed,
  failed, or cancelled) and aborts on `queued`.
- It had no prevention deliverable. This plan adds the clone regression test and the live
  clone-selection rejection check.
- It started Chrome on a fixed port/profile without a reuse/conflict check, and treated a
  swallowed UI delete error as success. This plan verifies card disappearance plus DB state.
- It assumed the version cards were directly clickable; the list is collapsible, so this
  plan expands it explicitly. It also gates on API auth and always deletes a created clone.

## Approach

### 1. Add the clone-isolation regression test

If `delivery/webapp/node_modules` is absent, run `pnpm install` from the repo root first.

Edit `delivery/webapp/src/test/api/songsets/arrangement-persistence.test.ts`, inside the
existing `describe("duplicateSongset")` block. Reuse that block's mock pattern (four
`db.query.songsets.findFirst` results and a capturing `db.insert` implementation).

Add `it("starts a copied Songset with no Generated Transition selections or boundary settings", ...)`:

- Source `songsets` row: include `boundarySettings` with enabled `intro` and `outro`
  configs whose `takeId` and `selections` point at `"take-1"`.
- Source items: at least two, each with `glueEnabled: true`, `glueBeats: 8`, and
  `glueActiveTakeId: "take-1"`.
- Capture inserts by table, then call `duplicateSongset("songset-1", 1, "Copy", null)`.
- Assert every captured `songsetItems` row has `glueEnabled === false`,
  `glueActiveTakeId === null`, and the source's `glueBeats` unchanged.
- Assert the captured `songsets` insert has no `boundarySettings` property (the DB default
  `{}` applies).

No production code change is required: `duplicateSongset` already inserts
`glueEnabled: false`, `glueActiveTakeId: null`, and omits `boundarySettings`;
`duplicateSongsetItem` already does the per-item equivalent. This test exists to prevent a
future edit from silently restoring the leak.

Run:

```bash
cd delivery/webapp
pnpm test -- src/test/api/songsets/arrangement-persistence.test.ts
```

### 2. Read-only preflight; abort on any mismatch

Start the app as a long-lived service (bash tool `name: "sow-web"`,
`ready: { port: 8080 }`) from `delivery/webapp`:

```bash
SOW_WEBAPP_ENV_FILE=/opt/sow/.env_webapp pnpm dev:https
```

If `https://localhost:8080/login` already answers, reuse that listener instead of starting
a second one. Load `SOW_DATABASE_URL` for psql exactly as the runbook did:

```bash
set -a; . /opt/sow/.env; set +a
```

2a. Confirm the two retained versions and the single global pin:

```bash
psql "$SOW_DATABASE_URL" -Atc "
select j.id, j.resulting_take_id
from glue_jobs j join glue_takes t on t.id=j.resulting_take_id
where j.songset_id='hbWfCccGxN_JLQGBEqmdu' and j.target='junction'
  and j.dismissed_at is null and t.status='ready' and t.r2_key is not null
  and coalesce(t.seconds,0)>0 and t.purged_at is null
order by j.created_at;"

psql "$SOW_DATABASE_URL" -Atc "
select i.id, i.songset_id from songset_items i
where i.glue_active_take_id='467bbca3-20aa-403a-b37c-327180b16cb9';"
```

Expect the two rows `7bc199dd…/467bbca3…` and `d6983f22…/201fe6b2…`, and exactly one pin
row: `-D06canUS_5L_HRTsjSch | t8KyKEhBgDu5v6FMyu0j-`.

2b. Confirm the smoke clones' own takes are referenced nowhere else (item pin, boundary
`takeId` or `selections`, `glue_jobs.active_take_id`, or any render snapshot):

```bash
psql "$SOW_DATABASE_URL" -P pager=off -c "
with smoke_takes as (
  select unnest(array[
    'e432480f-57c6-4fc8-b71c-5810086cdc1c',
    '139c9672-d3af-4776-87e8-21bfcc05cfa6',
    'b8226c42-e232-49a1-a414-caa2e534dccd']::uuid[]) id
)
select
 (select count(*) from songset_items i
   where i.glue_active_take_id in (select id from smoke_takes)) as item_pins,
 (select count(*) from songsets s cross join lateral jsonb_each(s.boundary_settings) b
   where b.value->>'takeId' in (select id::text from smoke_takes)
      or exists (select 1 from jsonb_each_text(coalesce(b.value->'selections','{}'::jsonb)) e
                 where e.value in (select id::text from smoke_takes))) as boundary_refs,
 (select count(*) from glue_jobs j
   where j.active_take_id in (select id from smoke_takes)) as active_refs,
 (select count(*) from render_jobs r
   where r.glue_transitions::text like any (array['%e432480f-%','%139c9672-%','%b8226c42-%'])) as render_refs;"
```

Expect `0 | 0 | 0 | 0`.

2c. Confirm the unused take's own external references. Item pin must be exactly the one
smoke row above; boundary references must be `0`; its own job's `active_take_id` is fine;
render snapshots must be terminal:

```bash
psql "$SOW_DATABASE_URL" -P pager=off -c "
select
 (select count(*) from songsets s cross join lateral jsonb_each(s.boundary_settings) b
   where b.value->>'takeId'='467bbca3-20aa-403a-b37c-327180b16cb9'
      or exists (select 1 from jsonb_each_text(coalesce(b.value->'selections','{}'::jsonb)) e
                 where e.value='467bbca3-20aa-403a-b37c-327180b16cb9')) as boundary_refs;

select id, status from render_jobs
where glue_transitions::text like '%467bbca3-20aa-403a-b37c-327180b16cb9%';"
```

Expect `boundary_refs = 0` and only `JVHpfHI4KWAsFfzHFxUAo | completed`. If any row has
status `queued`, abort (do not delete a take an in-flight render will read).

2d. Run the ADR-0021 repair dry run across all users. It writes nothing without `--apply`.

```bash
cd delivery/webapp
pnpm exec tsx --conditions=react-server scripts/repair-borrowed-takes.ts
```

Expect exactly `{"apply":false,"junctions":3,"boundaries":3}`. Any other value means the
borrowed references are not confined to the two smoke clones: **stop, do not delete
anything, and report the counts.**

### 3. Delete the two smoke Songsets in the app

Launch a cert-tolerant headless Chrome as a long-lived service named `sow-chrome` on a
free port with a fresh profile. Use 9222; if it is occupied, use 9223 and pass
`http://127.0.0.1:9223` as `cdp_url` below.

```bash
/usr/bin/google-chrome --headless=new --no-sandbox --disable-dev-shm-usage \
  --ignore-certificate-errors --remote-debugging-port=9222 \
  --user-data-dir="$(mktemp -d /tmp/sow-chrome-profile.XXXXXX)" about:blank
```

Open `https://localhost:8080/login` via
`browser.open({ name: "sow", url: "https://localhost:8080/login", app: { cdp_url: "http://127.0.0.1:9222" } })`.
Sign in with `tab.fill("#email", process.env.SOW_WEBAPP_TESTUSER_LOGIN)`,
`tab.fill("#password", process.env.SOW_WEBAPP_TESTUSER_PASSWORD)`, then
`tab.click("button[type='submit']")`. If the redirect stalls, `tab.goto("https://localhost:8080/songsets")`.

For each id in `["t8KyKEhBgDu5v6FMyu0j-", "TmfbxfN_P-uvgXw7XMZ0S"]`:

1. `tab.goto("https://localhost:8080/songsets")`; type the Songset name into
   `[data-testid="songset-search-input"]` and press Enter.
2. Open `[data-songset-id="<id>"] button[aria-haspopup="menu"]`.
3. Click the menu item `Delete` / `刪除`.
4. In the open dialog (`[role="dialog"]`), click the destructive `Delete` / `刪除` button.

The list swallows API errors in its client handler, so success is proven by the card
disappearing and the DB, not by a toast. If the card remains, retry the delete once; if it
still remains, stop and report. Do not clear pins with SQL.

### 4. Prove the pin is gone (gate before deleting the version)

```bash
set -a; . /opt/sow/.env; set +a
psql "$SOW_DATABASE_URL" -P pager=off -c "
select
 (select count(*) from songsets where id in
   ('t8KyKEhBgDu5v6FMyu0j-','TmfbxfN_P-uvgXw7XMZ0S')) as songsets_left,
 (select count(*) from songset_items
   where glue_active_take_id='467bbca3-20aa-403a-b37c-327180b16cb9') as item_pins,
 (select count(*) from songsets s cross join lateral jsonb_each(s.boundary_settings) b
   where b.value->>'takeId'='467bbca3-20aa-403a-b37c-327180b16cb9'
      or exists (select 1 from jsonb_each_text(coalesce(b.value->'selections','{}'::jsonb)) e
                 where e.value='467bbca3-20aa-403a-b37c-327180b16cb9')) as boundary_refs;

select id, purged_at is not null as purged, r2_key
from glue_takes where id in
  ('b8226c42-e232-49a1-a414-caa2e534dccd',
   'e432480f-57c6-4fc8-b71c-5810086cdc1c',
   '139c9672-d3af-4776-87e8-21bfcc05cfa6',
   '201fe6b2-bb25-400d-bd29-bdd84f5a4ba8');"
```

Expect `0 | 0 | 0`; the three smoke-owned takes purged with `r2_key` null; the in-use take
`201fe6b2…` not purged and still keyed.

Then run the dry run again; expect `{"apply":false,"junctions":0,"boundaries":0}`. If not,
stop: a borrowed reference remains and the delete would still be refused.

### 5. Delete the unused version in the app

- `tab.goto("https://localhost:8080/songsets/hbWfCccGxN_JLQGBEqmdu")`.
- Click `[data-testid="arrange-button-pHRmxfMIYrOwUX0Go7PrZ"]`; wait for
  `[data-testid="arrangement-sheet"]` and scroll to `[data-testid="arrangement-glue"]`.
- The version list is collapsible and may open collapsed. If
  `[data-testid="glue-version-7bc199dd-2ebf-4b05-8076-d84cf9d5a6f8"]` is hidden, click
  `[data-testid="glue-toggle-junction"]` inside `[data-testid="arrangement-glue"]`.
- Confirm two version cards:
  - `[data-testid="glue-version-d6983f22-dc62-4170-8f72-5480ab6f7000"]` contains
    `[data-testid="glue-version-in-use"]` and its `[data-testid="glue-version-delete"]`
    is disabled.
  - `[data-testid="glue-version-7bc199dd-2ebf-4b05-8076-d84cf9d5a6f8"]` has no in-use
    label and an enabled `[data-testid="glue-version-delete"]`.
- Click that delete button; in the alert dialog titled "Delete this version?" click the
  destructive `Delete` / `刪除` action.
- Expect no `[data-testid="glue-action-error"]`, the `7bc199dd…` card disappears, and the
  `d6983f22…` in-use card remains. Reload once and confirm it stays gone.

### 6. End-to-end clone-isolation proof (create, inspect, attempt sharing, delete)

Use a curl cookie jar so the checks are explicit; the browser session stays for the UI
inspection.

```bash
set -a; . /opt/sow/.env; set +a
COOKIE=/tmp/sow-clone-check.cookies
curl -sk -c "$COOKIE" -X POST https://localhost:8080/api/auth/sign-in/email \
  -H 'content-type: application/json' \
  -d "$(jq -n --arg email "$SOW_WEBAPP_TESTUSER_LOGIN" --arg password "$SOW_WEBAPP_TESTUSER_PASSWORD" \
        '{email:$email,password:$password}')"
```

If that request is not `200` or the jar contains no session cookie, stop and report; do not
try alternate auth.

Create a temporary clone:

```bash
CLONE_JSON=$(curl -sk -b "$COOKIE" -X POST \
  https://localhost:8080/api/songsets/hbWfCccGxN_JLQGBEqmdu/duplicate \
  -H 'content-type: application/json' \
  -d "{\"name\":\"clone-isolation-check-$(date +%s)\",\"description\":null}")
CLONE_ID=$(jq -r .id <<<"$CLONE_JSON")
```

If `CLONE_ID` is null/empty, stop. Query the clone:

```bash
psql "$SOW_DATABASE_URL" -P pager=off -c "
select s.id, s.boundary_settings = '{}'::jsonb as empty_boundaries,
       count(i.id) as items,
       count(*) filter (where i.glue_enabled or i.glue_active_take_id is not null) as pinned,
       (select count(*) from glue_jobs j where j.songset_id=s.id) as jobs
from songsets s join songset_items i on i.songset_id=s.id
where s.id='$CLONE_ID' group by s.id, s.boundary_settings;"
```

Expect `empty_boundaries = t`, `items = 2`, `pinned = 0`, `jobs = 0` (hbWf has exactly two
items: `pHRmxfMIYrOwUX0Go7PrZ` at position 0 and `DSXoBJR7Nu0ObAgIvia1t` at position 1).
`glue_enabled` is a `boolean` column, so the predicate is bare, not `<> 0`.

Attempt the exact sharing path: select the source's in-use take on the clone's item 0.
The clone's adjacency and descriptor match hbWf's, so only the same-Songset job guard can
reject this.

```bash
CLONE_ITEM_ID=$(psql "$SOW_DATABASE_URL" -Atc \
  "select id from songset_items where songset_id='$CLONE_ID' order by position limit 1;")
HTTP=$(curl -sk -o /tmp/sow-clone-patch.json -w '%{http_code}' -b "$COOKIE" \
  -X PATCH "https://localhost:8080/api/songsets/$CLONE_ID/items" \
  -H 'content-type: application/json' \
  -d "{\"itemId\":\"$CLONE_ITEM_ID\",\"glueActiveTakeId\":\"201fe6b2-bb25-400d-bd29-bdd84f5a4ba8\"}")
echo "$HTTP"; jq -c . /tmp/sow-clone-patch.json
```

Expect `409` and `{"code":"GLUE_NOT_READY",...}`. Then assert no write:

```bash
psql "$SOW_DATABASE_URL" -Atc \
  "select glue_enabled, glue_active_take_id from songset_items where id='$CLONE_ITEM_ID';"
```

Expect `f|` (false and null).

Attempt the boundary path with hbWf's intro take:

```bash
HTTP=$(curl -sk -o /tmp/sow-clone-boundary.json -w '%{http_code}' -b "$COOKIE" \
  -X PATCH "https://localhost:8080/api/songsets/$CLONE_ID" \
  -H 'content-type: application/json' \
  -d '{"boundary":{"target":"intro","takeId":"1326c8b1-9e9a-4d73-9b38-cc038605cebe"}}')
echo "$HTTP"; jq -c . /tmp/sow-clone-boundary.json
```

Expect `409` and `{"code":"GLUE_STALE_SNAPSHOT",...}`; the clone's `boundary_settings`
must still equal `'{}'`.

UI inspection: `tab.goto("https://localhost:8080/songsets/$CLONE_ID")`, click
`[data-testid="arrange-button-$CLONE_ITEM_ID"]`, wait for `[data-testid="arrangement-glue"]`,
then click `[data-testid="glue-toggle-junction"]` if the junction list is collapsed. Assert
there are zero `li[data-testid^="glue-version-"]` elements and no
`[data-testid="glue-version-in-use"]` inside `[data-testid="glue-version-list-junction"]`.

If either PATCH unexpectedly returns 200, the guard is missing: delete the clone anyway,
stop, and report the response bodies. Always delete the clone before stopping:

```bash
curl -sk -b "$COOKIE" -X DELETE "https://localhost:8080/api/songsets/$CLONE_ID"; echo
```

Expect `{"success":true}` and `select count(*) from songsets where id='$CLONE_ID'` = 0.

### 7. Final post-state

```bash
set -a; . /opt/sow/.env; set +a
psql "$SOW_DATABASE_URL" -P pager=off -c "
select dismissed_at from glue_jobs where id='7bc199dd-2ebf-4b05-8076-d84cf9d5a6f8';
select purged_at, r2_key from glue_takes where id='467bbca3-20aa-403a-b37c-327180b16cb9';
select purged_at, r2_key is not null as has_r2
  from glue_takes where id='201fe6b2-bb25-400d-bd29-bdd84f5a4ba8';
select glue_active_take_id from songset_items where id='pHRmxfMIYrOwUX0Go7PrZ';"
```

Expect: job `dismissed_at` non-null; `467bbca3…` purged with `r2_key` null; `201fe6b2…`
not purged with its key; hbWf item 0 still pinned to `201fe6b2…`.

Then the dry run one last time: `{"apply":false,"junctions":0,"boundaries":0}`.

## Critical files & anchors

- `delivery/webapp/src/lib/db/songsets.ts` — `duplicateSongset` (~3174): the write shape
  the new test pins; `duplicateSongsetItem` (~1903) and the `updateSongsetItem` take guard
  (~2146) are the existing prevention.
- `delivery/webapp/src/lib/glue/jobs.ts` — `deleteReadyVersion` (`itemRef` guard ~1227):
  explains the refusal and the global item scan.
- `delivery/webapp/src/lib/glue/cleanup.ts` — `deleteWithGlue` (~80): protects takes still
  referenced elsewhere while deleting a Songset.
- `delivery/webapp/scripts/repair-borrowed-takes.ts` + `src/lib/glue/repair-borrowed-takes.ts`
  — the 3/3 → 0/0 gate (never `--apply` here).
- `delivery/webapp/src/components/songset/GlueVersionList.tsx` — version card and delete
  test ids (~203, ~289) and the confirm dialog (~865).

## Verification

1. `cd delivery/webapp && pnpm test -- src/test/api/songsets/arrangement-persistence.test.ts`
   passes, including the new "starts a copied Songset with no Generated Transition
   selections or boundary settings" case.
2. Preflight dry run is exactly `{"apply":false,"junctions":3,"boundaries":3}`; the three
   smoke-owned takes' external reference counts are all zero; the unused take's render
   reference is only the completed `JVHpfHI4KWAsFfzHFxUAo`.
3. Both smoke Songsets are gone; `songsets_left = 0`, `item_pins = 0`, `boundary_refs = 0`;
   dry run `0/0`.
4. The UI delete of `7bc199dd…` succeeds with no error; after reload only the
   `d6983f22…` in-use card remains; `467bbca3…` is purged and its job dismissed.
5. The temporary clone has `empty_boundaries = t`, `pinned = 0`, `jobs = 0`; the foreign
   junction selection returns 409 `GLUE_NOT_READY`; the boundary selection returns 409
   `GLUE_STALE_SNAPSHOT`; both leave the clone unchanged; the clone is deleted.
6. Final state: `201fe6b2…` and hbWf item 0 are untouched; dry run `0/0`.

## Observed results (run 2026-12-04/05 against `/opt/sow/.env_webapp`'s database)

All six verification items above held:

| gate | observed |
|---|---|
| regression test | 27/27 pass in `arrangement-persistence.test.ts` |
| 2b smoke takes | `item_pins 0 \| boundary_refs 0 \| active_refs 0 \| render_refs 0` |
| 2c unused take | `boundary_refs = 0`; render ref only `JVHpfHI4KWAsFfzHFxUAo \| completed` |
| 2d dry run | `{"apply":false,"junctions":3,"boundaries":3}` |
| after §3 deletions | `songsets_left 0 \| item_pins 0 \| boundary_refs 0`; three smoke takes purged, `201fe6b2…` keyed |
| §4 dry run | `{"apply":false,"junctions":0,"boundaries":0}` |
| §5 version delete | job `dismissed_at` 2026-12-04 16:59:30Z; `467bbca3…` purged, `r2_key` null; reload shows only the `d6983f22…` in-use card |
| §6 clone | `empty_boundaries t \| items 2 \| pinned 0 \| jobs 0`; junction PATCH `409 GLUE_NOT_READY`; boundary PATCH `409 GLUE_STALE_SNAPSHOT`; 0 version cards; deleted |
| §7 post-state | `201fe6b2…` not purged and keyed; hbWf item 0 still `201fe6b2…`; dry run `0/0` |

Two SQL details differ from a naive reading of the schema: `songset_items.glue_enabled` is
`boolean` (not `0`/`1`), and `glue_jobs` has no `status` column — the take's `status` lives
on `glue_takes`. The snippets above already use the corrected forms.

## Assumptions & contingencies

- The app under test is this working tree at HEAD, which contains `94f2cd15` (verified
  ancestor). If a separate production deployment serves users, deploy that commit before
  relying on clone isolation; the local dev server cannot fix an older deployment.
- `/opt/sow/.env` and `/opt/sow/.env_webapp` point at the same production database
  (`ep-calm-mode-b33utavj…/neondb`); both were verified for this run. If they diverge,
  stop: the psql gates would not describe the app's database.
- `SOW_WEBAPP_TESTUSER_LOGIN` and `SOW_WEBAPP_TESTUSER_PASSWORD` are exported; if either is
  missing, stop and report. Do not attempt alternative auth or direct SQL writes.
- The two smoke Songsets are the only holders of user 15's borrowed references. If the
  preflight dry run is not 3/3, abort before deleting anything.
- Deleting the smoke Songsets permanently removes their three own ready takes
  (`b8226c42…`, `e432480f…`, `139c9672…`) and their audio; this is the approved fixture
  deletion. Takes owned by other Songsets are protected by `deleteWithGlue`.
- The completed render `JVHpfHI4KWAsFfzHFxUAo` keeps its own output; deleting the unused
  take removes only the historical input key its old snapshot names. If a `queued` render
  references the take, abort before deletion.
- Do not run `pnpm test:postgres-smoke` with `SOW_DATABASE_URL` sourced from `/opt/sow/.env`:
  that suite writes users and songs into whatever database the URL names. It is not part of
  this runbook.
- If the version delete returns `GLUE_VERSION_IN_USE` after step 4, stop and report the
  remaining reference; never clear pins with SQL.
- Do not run `repair-borrowed-takes.ts --apply`; the deletions are the chosen repair, and
  the dry run is the gate.
