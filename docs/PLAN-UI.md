# Plan UI - full ui pipeline management

status: done - all phases (0-7) implemented 2026-12-19: eslint, theme system,
uploads, settings/config editing, editable prompts/captions, artifact viewers,
client-side pipeline orchestration, delete actions, and phase-7 observability
(per-run logs, SSE run events, dashboard, season copy, zip export).

Post-plan UI/UX redesign (2026-12-21): hero + pipeline explainer + create CTA on
the projects view; accounts as cards with season chips and inline stats; create
form grouped into basics/media/collapsible advanced provider settings; sticky
translucent topbar with brand mark and icon controls; season view gains a
summary header (step/video progress), segmented tabs with counts, and a visual
pipeline stepper replacing the badge row; themed file-picker buttons. Neumorphic
depth softened throughout (smaller shadow radii, lighter insets, reduced radii).
Long button rows replaced with nav lists (`navlist` rows with filename + size,
active-row highlight) for videos-tab files and artifacts-tab files. Account
cards show a character thumbnail via new `GET /projects/{account}/character`
(newest `char-*` image across seasons; cards hide it on 404). lint/test/build
pass; both themes verified in-browser.

Post-plan follow-ups (2026-12-21, cont.): projects view renamed accounts ->
workspaces and season-creation labels -> "new project"; uniform 12px control
radii and 18px panel radii; topbar restyled as a rounded raised panel; ambient
viewport-wide background; creation panel is opt-in (hero "+ new project" CTA,
panel hidden when workspaces exist). The asr device moved out of the
per-season run card into the main settings: `project/config.json` gains a
top-level `asr_device` field (env override `SOCIALS_ASR_DEVICE`), `GET/PUT
/settings` expose it, and asr runs resolve the device from the main config
(falls back to cuda-else-cpu auto-detect when empty).
scope: extends TASK.md workflows 8 + 9 (api server, client interface) into a
full pipeline-management UI: eslint enforcement, light/dark theming, file
uploads, global + season settings management, per-step artifact viewing,
editable prompts/captions, one-click pipeline runs, and delete actions.
depends on PLAN-5 (done) - builds directly on app/server.py + app/api_models.py
and web/ (Vite + Preact + TS + @preact/signals, neumorphism CSS)

decisions confirmed by owner 2026-12-19:

- **file inputs: upload AND filesystem paths.** init form gains a multipart
  upload endpoint; pasting a server-side path stays possible as an alternative
- **global settings: LLM endpoint + per-season config editing.** both edit the
  JSON files in place (`project/config.json`, season `config.json`), with env
  overrides still winning at read time
- **editable artifacts: prompts and captions only.** episode mp3 segments and
  analysis JSON stay read-only for now
- **delete actions are a core phase**, not deferred
- **theme: system default** (`prefers-color-scheme`) with a manual override
  persisted in localStorage
- **asr: importable, not shelled out.** `lyrics[asr]` (demucs/qwen3-asr/torch)
  moved from the `asr` extra to required dependencies in pyproject.toml; the
  project venv imports `src.split`/`src.lyrics`/`src.align` directly, so the
  server runs asr in-process like every other workflow. torch stays lazily
  imported inside asr function bodies - verified not loaded for any other
  workflow or by `socials serve`
- **all suggested extras incorporated** into this plan (phase 7 below), and the
  pipeline runner stays client-side on top of existing single runs

existing facts this plan builds on (already implemented, do not redo):

- `/api/v1` REST server with run registry + runs.json mirror, bearer auth,
  `GET /projects`, `GET /projects/{account}/seasons`, `POST .../init`,
  `GET .../status`, `POST/GET .../runs`, `GET /runs/{id}`, prompt/caption/
  request text endpoints, video delivery endpoint, `GET /health`
- web client with projects list (season buttons), season view tabs
  (workspace/episodes/videos/runs), workflow triggers with run polling,
  prompt + caption + captured provider-request viewers, video playback
  (blob fetch so bearer auth works), run history table, api key field in the
  top bar
- LLM request/response capture files (`llm-request-*`/`llm-response-*`) and
  wire-request captures (`<season>-<ep>.request.json`) already written by the
  workflow modules

open questions resolved 2026-12-19:

- **ASR availability**: RESOLVED - `lyrics[asr]` is now a required dependency;
  `socials asr` and the server's asr step run in-process from the project venv
- **init multipart size limits**: 200MB cap, stream-to-disk instead of
  buffering the whole upload in memory (as proposed)

## phase 0 - code style tooling (eslint)

- add to `web/package.json` (devDependencies): `eslint`, `typescript-eslint`,
  `eslint-plugin-preact` (or `@preact/eslint-plugin` for hooks rules),
  `eslint-plugin-react-hooks` (Preact-compatible rules)
- add `web/eslint.config.js` (flat config): recommended TS rules + hooks
  rules-of-hooks + preact/jsx-runtime + no-console warning; keep the project's
  style (double quotes, semicolons)
- `npm run lint` script; add `npm run lint` to the AGENTS.md web check line
- run and fix whatever it finds as part of phase 0 (expect: unhandled promise
  voids, missing deps in hooks)

## phase 1 - light/dark theme support

- refactor `web/src/style.css` to define all neumorphism tokens as CSS custom
  properties under `:root` (light) and `html.dark` (dark); no component-level
  color literals left
- default follows `prefers-color-scheme`; `matchMedia` listener for live
  system changes when no override is set
- manual override: topbar toggle (light/dark/system tri-state, or a simple
  toggle + "use system" reset); stored in localStorage under a new key
  (`socials_theme`); applied before first paint via a small inline script in
  `web/index.html` to avoid a flash of the wrong theme
- vitest + eslint keep passing; verify both themes in a browser

## phase 2 - uploads + season config editing (backend, then UI)

backend (app/server.py + app/api_models.py):

- multipart upload endpoints under auth:
  - `POST /projects/{account}/seasons/{season}/upload` accepting one of
    `audio` / `image` / `style_image` file fields; stores into the season dirs
    (`audio/<account>-<season>-song.<ext>`, `image/char-*`, `image/style-*`
    following the init.py naming convention); returns the stored relative path
- `GET /projects/{account}/seasons/{season}/config` -> season config fields
  (provider, provider_model, resolution, aspect_ratio, episode_count,
  episode_duration, theme, song info)
- `PUT` same path -> validate with pydantic + `config._validate_season_fields`
  semantics, write season `config.json` atomically via `config.save_json`
- `GET /settings` + `PUT /settings` -> project LLM config (model, base_url);
  writes `project/config.json` llm section only; env overrides still win at
  read time (documented in the UI)

web UI:

- init form: for audio/image/style_image, a file input (upload) OR a text
  input (server path); upload happens first, then init is called with the
  returned server paths; show upload progress state and errors (size limit)
- season config editor panel in the season view (workspace tab or a new
  "config" tab): editable episode_count, episode_duration, provider/model,
  resolution, aspect ratio, theme; save button with server validation errors
  surfaced inline; mark prompts as stale when prompt-affecting fields change
  (episode count/duration/theme) - informational only
- settings page (new top-level view): LLM model + base URL fields; test
  connection button that reuses `GET /health`

## phase 3 - editable prompts + captions

backend:

- `PUT /projects/{account}/seasons/{season}/prompts/{episode}` - overwrite
  `<season>-<episode>.txt`; reject traversal via `_safe_child`; 404 when the
  prompt file does not exist (regenerate instead of create)
- `PUT .../captions/{episode}` - same for `<season>-<episode>.caption.txt`

web UI:

- episodes tab: prompt/caption panels gain an edit mode (textarea) with
  save/reset; dirty-state indicator; after save, re-run the video step hint
  for that episode (the sha changes, so a normal `video` run regenerates it -
  this already works and needs no extra logic)

## phase 4 - artifact viewers per pipeline step

- **audio step**: new "audio" tab in the season view - spectrogram image,
  loudness summary (from `analysis/loudnorm.json`), episodes list with
  timecodes, ebur128 summary; all read-only
  (needs `GET .../artifacts?name=...` style static files under audio/, or
  extend the status model with analysis fields)
- **asr step**: lyrics JSON viewer (qwen output) + aligned lyrics view;
  vocals presence indicator (file exists/missing)
- **image step**: character/style image thumbnails (static file serving for
  `image/`), character + style analysis JSON viewers
- **llm audit trail**: per-workflow listing + content viewer for
  `llm-request-*`/`llm-response-*` capture dirs (analysis, image_analysis,
  prompt); reuse the existing request-json viewer pattern
- **video step**: existing videos tab stays; add per-episode manifest detail
  (already partially there) plus provider request viewer (exists for
  generated episodes)
- backend needs: a guarded static-artifacts endpoint (`_safe_child`-based) so
  the web client can fetch images/JSON from arbitrary season subdirectories
  without exposing the whole project root

## phase 5 - full pipeline orchestration

web UI:

- "pipeline" view/run mode: run the chain `audio -> image -> prompts ->
  caption -> video` (asr optional, on by default in the UI) for one
  season, sequentially, reusing the existing single-workflow run mechanism
  (one RunStatus per step, driven by the client) rather than a new backend
  runner - keeps the server stateless and resumable (a failed step stops the
  chain; restart resumes at the first incomplete step)
- per-step status derived from season status (analysis_exists,
  image_analysis, prompts_exist, captions_exist, manifest states) with a
  visual pipeline diagram showing completed/current/blocked steps
- gate: prompts step review before video - the UI encourages opening the
  episodes tab to edit prompts before launching the video step

## phase 6 - delete actions

backend:

- `DELETE /projects/{account}` - removes the account dir (confirm via
  required query param `confirm=<account>` or JSON body flag)
- `DELETE /projects/{account}/seasons/{season}` - same pattern; refuse while
  a run is in flight for that season (reuse `in_flight` set)

web UI:

- delete buttons with typed-confirmation dialogs on the projects list and
  season view; refresh after delete

## phase 7 - polish and observability (suggested extras, confirmed)

- **per-run log capture**: the server captures each workflow run's log output
  (rich/console handler attached per run, buffered in the RunRegistry and
  tail-saved to `<root>/runs/<run-id>.log`); run history rows open a detail
  modal showing progress + log tail; logs also make the async `to_thread`
  runs debuggable
- **SSE run updates instead of polling**: `GET /runs/{id}/events` (text/event-
  stream) pushes run state changes; the web client subscribes per active run
  and falls back to polling when the stream drops; keeps the server stateless
  (events derive from registry updates)
- **multi-account dashboard**: projects view gains an aggregate summary -
  per-account counts of seasons, episodes completed, failed entries, and
  pending videos (computed server-side in one `GET /dashboard` endpoint from
  manifests/runs, no per-season status calls)
- **season duplication**: `POST /projects/{account}/seasons/{season}/copy`
  with `target` - copies config + selected artifact categories (images,
  prompts; audio/video optional flags) without re-running the LLM
- **prompt/caption export bundle**: `GET .../export` returns a zip of the
  season's prompt/caption (optionally manifest + analysis) for review off-line

## checks and acceptance

- after every phase: `uv run ruff check`, `ruff format --check`,
  `pytest -q`, `ty check`, `pyrefly check`; from `web/`: `npm run lint`
  (new), `npm test`, `npm run build`
- new tests: upload endpoints (tmp_path, small bytes), config GET/PUT
  validation, prompt/caption PUT (traversal + 404 + overwrite), settings
  PUT, delete endpoints (in-flight 409, confirm param), web tests for the
  api.ts additions and theme store
- AGENTS.md and docs/README.md updated in the final phase (new views, lint
  command, endpoints)

phase order for implementation: 0 -> 1 -> 2 -> 3 -> 4 -> 5 -> 6 -> 7 (7 last;
each phase shippable on its own)
## deviations (frontend audit, 2026-12-25)

Full end-to-end frontend audit (all views + api client + store + css). Fixes:

- `web/src/views/season.tsx`: the workspace tab's multi-step chain used a
  module-level `settledRun(props, runId)` that polled a captured props
  snapshot; Preact replaces component props objects on every parent re-render,
  so the chain never saw the started run and hung until the 3h timeout. The
  wait moved into `SeasonView` as a `settleRun` callback reading the live
  status signal, passed to `WorkspaceTab`.
- `season.tsx`: the videos table used `file ?? "no video yet"` but
  `videoFile()` returns `""` for missing files - the fallback never fired;
  now `||`.
- `season.tsx`: the workspace stop button gated on `busy`, so a run adopted
  from another tab could not be stopped; it now gates on the live run alone.
- `season.tsx`: `stepDone("dlss")` required a sidecar per episode even when
  `dlss_ops` is empty (server treats "" as "disabled, nothing to do"); with
  an empty chain the step is done once every episode video is generated.
- `season.tsx`: the live-run poller effect's `liveRunId.value` dependency is
  load-bearing (module-scope signals re-render on write; the dep pins the
  effect lifetime to the tracked run) - eslint-disable with justification
  instead of the misleading "unnecessary dependency" warning.
- `web/src/style.css`: added the missing `.run-livebar` rules (the class was
  referenced but had no rule).
- new tests `web/src/season.helpers.test.ts` (8) cover `stepDone` (incl. the
  empty-dlss-chain case) and `stagesFor`; all web checks + the six backend
  checks pass (lint clean, 22 vitest, build; 315 pytest).

## deviations (frontend audit round 2, 2026-12-25)

full end-to-end re-audit of every frontend workflow after the backend
audit round 4 churn; fixes:

contract drift from the backend fixes:
- web/src/views/projects.tsx: local episode-duration validation was still
  capped at (0, 60] while the API moved to (0, 600] — raised to match, and
  app/init.py's own CLI check was raised too (it was the half-migrated
  half: pydantic accepted 120s but init_main rejected it)
- web/src/views/settings.tsx: blanked model/base_url fields were sent as ""
  and 422'd the whole save; with the partial-PUT backend they are now
  omitted (the stored value survives); blank device/ffmpeg_path/api_key
  stay legal and are still sent

logic faults:
- web/src/views/projects.tsx: the auto-opened create card (empty account
  list) could never be dismissed — onClose only cleared the CTA flag while
  the empty-list clause kept it mounted; a `createDismissed` state now
  sticks until a project is created again
- web/src/views/season.tsx: module-scope live-run signals leaked the
  previous season's finished-run pane into a season with no runs
  (setLiveState only adopts, never clears); the view now resets the pane on
  mount (App keys by account/season, so the status load re-adopts in-flight
  runs)
- web/src/views/season.tsx: stepDone("finalize") ignored compress
  "skipped" — a no-compress finalize (compress checkbox off) left the step
  stuck not-done forever; skipped deliveries now count
- web/src/views/season.tsx: stepDone("image") treated a style-only
  analysis as done; the character bible is the required artifact
- web/src/views/season.tsx: whole-season guides/prompts regeneration
  swallowed run failures (busy just cleared); failed runs now surface the
  server error like the per-episode flows already did
- web/src/views/season.tsx: the ArtifactViewer text branch had no
  stale-response guard (fast artifact switches could paint the older
  fetch); ASR stem blob URLs leaked when the stem set changed (revoke +
  prune dropped)
- web/src/App.tsx: added an ErrorBoundary around the view area — one
  throwing view no longer blanks the whole app
- web/src/api.ts: errorDetail fell back to statusText which is EMPTY for
  every HTTP/2 response (blank error lines) — now `HTTP <status>`;
  request() force-set content-type: application/json for any body (a
  future FormData caller would clobber the boundary) — string bodies only;
  putText/uploadFile had no non-JSON guard (raw SyntaxError on a proxy
  mishap)
- web/src/views/settings.tsx: the settings load did not refetch on API-key
  change (a 401 only recovered via remount) — follows the projects-view
  apiKeySignal contract
- web/src/views/projects.tsx: account name had no local pattern check,
  episodes accepted "0x10" via Number(), and required audio/image never
  gated the submit before uploads — all validated locally now

tests: api.test.ts (+2: HTTP/2 error fallback, multipart content-type),
season.helpers.test.ts (+2: style-only image not done, skipped compress
finalizes). web: lint clean, 25 vitest, build green; backend 343 pytest +
five linters green.

verified clean (do not re-audit): URL construction vs server routes,
partial-PUT full-body round-trips (all save() send whole configs),
settleRun live-signal chain, poll races (loadSeq guards), audio transport
master/slave sync, lyric word grouping/seek, watermark+dlss range bounds
vs backend, delete confirm flows, video-fit localStorage, export/copy blob
downloads, JsonPanel guards, style.css balance + load-bearing classes,
vite/eslint/tsconfig aliases.

## follow-up (2026-12-31): run-log card rework + real progress reporting

- the run-log card's vertical title is now just "run log"; the current step
  (workflow + run id + status badge) is displayed inside the card instead
- two progress bars: an "overall" bar across the whole run chain (all
  selected workflows combined, smoothed with the running task's fraction)
  and an individual bar for the running task (e.g. `video 2/9`); a lone
  adopted run has no chain, so both bars mirror its own progress
- fixed: the video workflow's per-episode progress reports never reached
  the UI (the bar sat at 0/N for the whole run) - the ThreadPoolExecutor
  workers were not the run thread, and both progress.report and the
  run-log filter key on the thread name; workers are now renamed to
  `run-<id>` (their log lines land in the run log too)
- tela serve job polling forwards the job's live 0..100 `progress`
  percentage as an intra-step `detail` fraction (new Progress/RunProgress
  field + progress.set_detail); the UI blends it into the bar so tela —
  the only provider reporting progress inside a job — advances smoothly
  while an episode renders

## follow-up (2027-01-01): run goes through the queue (run/queue merged)

- the workspace "run" and "queue" cards are one card with a single button
  row: queue (stage the selection — pipeline order, current options), clear,
  run (execute pending items one at a time; resume after a failure), stop —
  every button carries an icon (stop = new Ico.stop f04db, verified against
  the MDI webfont CSS); the queue list (per-row run+remove) is a sub-block
  of the same card
- server: the queue is stage-only — `POST /queue` never starts the drain on
  its own (the first version auto-started it, but then queue vs run would be
  pointless); the user presses run (`POST /queue/run`) to execute. Items
  added mid-drain are still picked up on the drain's next pass, so work can
  be appended while the queue runs
- the client-side run chain (settleRun loop + chainBusy/Current/Failed/
  Done signals) is gone: the chain state is derived each render from the
  polled queue (busy = this season has pending/running items or an active
  live run; failure = the tracked chain's failed item; overall progress =
  succeeded tracked items). SeasonView keeps a `chainIds` module signal
  (the queue item ids a run enqueued) to scope failure/progress to the
  chain the user started
- queue-driven runs are adopted into the live pane as soon as the queue
  poll sees their run_id, so progress/log/stop attach immediately
- queue remains in-memory (lost on server restart) - accepted and
  documented in the README
- progress bar fixes (same day): the live rich bar's prefix is now FIXED to
  the begin() step name - per-step labels are appended at the END of the
  line (a `note` task field in a trailing TextColumn), never replacing the
  prefix; and the image workflow's no-style-images early return now reports
  the final step ("style skipped"), so the bar reaches its total instead of
  hanging at 1/2.
- log trim (same day): reuse/skip messages no longer carry flag hints
  ("(--force to redo)"); the informative parts (e.g. "song sha matches",
  "already finalized (skip)") stay.
- "reused" note (same day, owner: keep the status binary, add a note
  column): workflows gained an exit-code convention - `config.EXIT_REUSED`
  (2) = the run generated NOTHING (every step hit its reuse/skip/
  up-to-date branch; partial reuse still counts as work). The server maps
  it to succeeded + `note: "reused"` on the run record and the queue item;
  `RunStatus`/`QueueItem` carry `note`, and the queue table has a "note"
  column. Every workflow implements it (madmom/analyze/asr/image/guides/
  prompts/caption/video/dlss/finalize; init is exempt - it always rewrites
  its config); helper contracts changed where reuse was unobservable
  (`_load_or_request_episodes` returns a worked flag, `_extract_episodes`
  returns a count, `maybe_concat_full` returns whether it built, dlss
  short-circuits fresh sidecars in the workflow before calling
  `dlss_episode`). Queue drain is unaffected: a reused run is a success.
- run-log card restructure (same day, owner): run selection and run
  execution are split into two cards. The "run" card stages only - the
  queue button plus the staging hint remain; the old combined button row
  (clear/run/stop) moved out. The "run log" card is ALWAYS visible (owner
  picked this over gating) and hosts: a head line that shows the current
  job ("current job: <workflow> · run <id>") while a run is live and
  "server idle" otherwise (no stale last-job state - the queue table
  already carries the outcome), the two progress bars (track height and
  label size raised, 10->16px / 12->14px), the clear/run/stop row, the
  queue table with the note column and icon-only per-row actions, and the
  log panel (font shrunk to 11px, max-height capped at 300px - the log is
  the compact companion of the card, the bars are the focus). `hasLog`
  gating removed; season copy/export and danger cards unchanged.
- init reuse + fast-run log fetch (same day, owner): init is no longer
  exempt from the EXIT_REUSED convention - `initialize` now change-detects
  (new `_write_json_if_changed` for account/season config + the story
  episodes plan; media placement reports moved/removed via tuple returns;
  force segment cleanup, new seasons, llm-arg config writes and the
  video-source re-encode count as work) and returns 0 / EXIT_REUSED, so a
  no-op re-tile shows the "reused" note like every other workflow. The
  new-season endpoint accepts both codes. GOTCHA found while testing:
  `did_work or _write_json_if_changed(...)` short-circuits the WRITE away
  once did_work is already True - call the helper unconditionally.
  Second fix (owner: "(no log captured)" after a reused run): the log pane
  only fetched logs from `setLiveState` (season heartbeat), but a fully
  reused run finishes in under a second - the queue poll never sees it
  "running" and the heartbeat only adopts NON-terminal runs, so the pane
  stayed empty even though the run log file existed. `setLiveRun` now
  fetches the run's log on adoption, and WorkspaceTab's queue tick adopts
  the chain's newest finished run (module-scope chainIds/liveRunId) when
  no item is running, so fast runs land their log in the pane.
- card renames (same day, owner): the staging card is now titled "execute"
  and the execution/monitoring card "run" (was "run" / "run log"); the
  staging hint and README follow the new names.
- log checkbox (same day, owner): the run card head gained a "log"
  checkbox next to "follow" (unchecked by default) that shows/hides the
  raw log panel - the queue table + progress bars are the default view.
- head alignment (same day, owner): follow + log checkboxes were scattered
  by the head's space-between (follow ended up mid-row); they now sit in
  one right-aligned group (`.run-log-toggles`, margin-0 checkboxes) beside
  the status text.

## global run console (dock + topbar pill)

The queue/drainer is server-wide, so the run UI stopped being season-scoped:

- `web/src/runs.ts` (new): the single owner of run state - `liveRun`/`liveLog`/
  `liveRunId`, the staged chain (`chainOwner`/`chainSteps`/`chainIds`), the
  global queue signals, `dockOpen` (persisted in localStorage), and the
  module-level helpers every component writes through (`attachRun`,
  `adoptFromSeasonRuns`, `refreshQueue`, `queueAction`, `stageWork`,
  `stopLiveRun`). React-hooks' immutability rule rejects signal writes from
  event handlers, which is WHY the enqueue loop lives in `stageWork` rather
  than in the workspace component.
- `web/src/dock.tsx` (new): `RunDock` (fixed bottom console: collapsed status
  bar + expandable panel with progress bars, clear/run/stop, queue table, log
  tail behind the "log" checkbox) and `RunIndicator` (topbar pill, mounted last
  in the topbar, opens the dock). The dock owns the ONLY queue poller (2.5s).
- `RunProgressBar`/`RunLogProgress` moved to `components.tsx` (shared by the
  dock and the season tabs); `Ico.chevronUp` added.
- `season.tsx`: the workspace lost its run card, its queue poller and its log
  pane - it now only stages (`stageWork`) and hides copy/delete while this
  season has work in flight. `SeasonView` keeps the season-status heartbeat and
  writes the adopted run into the shared state.
- `style.css`: `.dock*` + `body[data-dock="open"] .app` bottom padding (the
  panel overlays the page bottom, so room is reserved for it). Dock surface
  (owner: "too close to other ui sections"): fully opaque `--bg-raised` (no
  bleed-through), a `::before` fade band above the dock edge so page content
  dissolves into it instead of colliding, stronger upward ambient shadow; the
  queue block in the panel gained a top hairline.

Verified live: stage -> "1 queued" in the pill and dock bar -> run -> reused
run's log rendered in the dock; queue cleared afterwards.

## follow-up (2027-01-01): app icon

`web/public/favicon.svg` is the mark: the brand orb (the same blue -> violet
gradient pair the topbar wordmark and the header button use) with a white music
note. `web/index.html` links it (`icon` svg + `alternate icon` png +
`apple-touch-icon` png); Vite copies `public/` into `dist/` as-is, so no
vite.config change is needed. The PNGs are raster fallbacks only - regenerate
them after editing the SVG with `python3 tmp/make_favicon.py` (needs cairosvg;
the project venv does not carry it. ImageMagick's `convert` must NOT be used as
a fallback - its SVG renderer ignores `<linearGradient>` and paints the orb
black).

## follow-up (2027-01-01): defaults + auto-save (owner decisions)

Owner asked for "set default" / "reset" in the new-project form (provider +
tweaks sections) and the dlss/watermark tabs, and questioned the "save
options" button. Decisions (asked): auto-save replaces the save buttons,
defaults are one root-level `project/defaults.json`, no copy-season action.

- Backend: `app/config.py` gained `PROVIDER/TWEAKS/DLSS/WATERMARK_DEFAULT_KEYS`,
  `defaults_path`/`load_defaults`/`default_season_values`/`save_defaults`
  (defaults.json is version-less; wrong keys dropped on read/write). The
  watermark IMAGE is per-season (file lives in the season dir).
  `load_season_config` now merges hardcoded < defaults.json < season values,
  so hand-edited/omitted keys inherit the defaults.
- `GET/PUT /api/v1/defaults` (api_models.DefaultsRequest, all-optional mirror
  of the managed keys; PUT validates the MERGED view - tweaks min<=max 400s,
  range breaks 422). CLI `init` is unchanged: the server passes every field
  through argv, so defaults.json governs the web form + missing-key loads.
- Frontend: api.ts exports the four key groups + `pickDefaults` +
  getDefaults/putDefaults. The create form prefills provider/tweaks from the
  server defaults (this also removed a real drift: `defaultForm()` hardcoded
  720p while the backend default is 1080p) and each of the two sections got
  a `DefaultsRow` ("set default" writes, "reset" restores into the form).
- DlssTab/WatermarkTab: debounced (500ms) auto-save gated by a `dirtyRef`
  (rename required - eslint react-hooks/immutability rejects a ref named
  `dirty` modified in handlers; the *Ref suffix is its escape hatch), with a
  saving…/saved indicator; "save options" deleted. The dlss tab still flushes
  a PUT before "run dlss"; the watermark autosave payload includes
  `watermark_image` so the upload lands without a save step. Both tabs got
  "set default"/"reset" (reset rewrites the season config via the autosave).

## follow-up (2027-01-01): subtle color pass

Owner: "a lot of white text on simple background - add some colors (be
subtle)". CSS-only (plus two cell classes), tinted strictly from the existing
tokens so both themes stay coherent:

- `label`, `th`, `.card h3` get faint accent mixes (30-45% accent into
  `--text-dim`); `.hint`, `table.kv td:first-child` and `.prompt-meta
  td:first-child` get faint violet mixes into `--text-dim`.
- Data tables (`.video-table`): the identity (first) column reads in accent -
  the `td:first-child` rule is deliberately AFTER the mono rule so the
  full-video table's mono filename cell stays identity-colored, not numeric -
  and numeric/time cells (`td.mono`) read in a violet mix. `table.kv td.mono`
  values get the same violet treatment.
- Present/absent marker cells (prompts tab prompt/caption columns) got
  `.cell-ok` (green, bold) / `.cell-dim` classes - the only tsx change
  (EpisodeTable in season.tsx).
- Active-row accent override (`.video-table tbody tr.active td`) still wins
  by specificity; `.muted` stays neutral.

## follow-up (2027-01-01): editable episode timing + final-video badge

- The init tab now exists for BOTH modes (was story-only). It edits the
  episode plan: episode duration always; total duration for story (episodes
  stay derived, ceil); explicit episode count for audio. "apply & re-tile"
  (story) PUTs the config keys then runs `init` (re-tiles episodes.json);
  "apply & re-cut" (audio) PUTs then runs `audio` WITH force - a fresh manual
  season otherwise reuses the stored plan and never resizes on a count change.
  An unchanged form reports "nothing changed" and sends nothing.
- Backend: `SeasonConfigRequest` gained `story_total_duration` (the merged-view
  story ceil check 400ed without it); `SeasonStatus` gained `episode_count`
  (the stored plan count - it diverges from episodes.json exactly when the
  config was edited without a re-cut, which the tab must not paper over).
- Homepage final-video indicator is PER SEASON (owner: "per-project, not
  per-card", boolean only): `SeasonSummary` gained `has_final_video` (any
  mp4 in the season's `video/` dir) and each season chip renders a gray
  film icon (`.chip-final`, `--text-dim`; owner: green "still stands out")
  when set. The earlier per-card count pill was removed; `GET /projects`
  still returns a `final_videos` aggregate (unused by the UI).
- Tests: 4 new test_server tests (round trip, invalid/cross-field 4xx,
  defaults fill omitted season keys, season value wins). 473 pytest,
  ruff/ty/pyrefly/pylint green; web lint/41 vitest/build green. Verified
  live on a temp :8010 server (autosave round trip on both tabs, set-default
  + reset on the create form, prefill 1080p); test defaults.json removed.
- Clickable path: each account card's `project/<account>` row is now a
  `button.account-path-btn` (unstyled, hover-accent) that POSTs
  `/projects/{account}/reveal`; the endpoint validates the account name (400),
  404s when the dir is missing, then opens it with `xdg-open` (`open` on
  macOS) detached - spawn failures are logged, never raised. 474 pytest
  (monkeypatched `_open_in_file_manager`), all checks green; verified live
  (curl 200/404 + browser hover title).
  Refinements (same day, owner): the button keeps the plain muted text look -
  the generic `button` rule adds a neumorphic ring, so the flat reset also
  kills box-shadow/border-radius/font-weight (on base, hover and active);
  `_open_in_file_manager` is WSL-aware per the owner's snippet - Windows
  `cmd /c start` (NOT `os.startfile`: ty and pyrefly both reject it and do
  not honor `# type: ignore`), macOS `open`, WSL-uname `wslview` falling
  back to `wsl-open` so the folder opens in the Windows Explorer, plain
  Linux `xdg-open`.

## follow-up (2027-01-01): no-bold pass across the UI

- Owner: "i dont like use of bold for text styling. always find something
  better!" Whole-stylesheet sweep of `font-weight` + every `<strong>`/`<b>`
  usage. New global rule `strong, b { font-weight: 500 }` normalizes all
  semantic emphasis (account names, tweak labels, dock workflow, settings
  group headers, run id) to medium. Heavy text styling demoted: all 600 ->
  500 (generic `button`, `label`, badges' peers, chips peers, step names,
  run pills/run statuses/progress labels, dropzone head, dock status/pct,
  stem labels, section/bass chips, spine titles, mode/radio pills, summaries,
  file-picker button); all 700/800 -> 500-600 (`.chip`, `.badge`, `.hero-sub`,
  cell-ok, transport-play, prompt-cut index, stage kind kept at 600 only as
  the tiny 8.5px uppercase tag). Emphasis now comes from color tokens,
  letter-spacing and size instead of weight: brand wordmark 600 + wider
  tracking, `.card h2`/`.season-head h2`/`.hero h2` given explicit
  500/500/600 + tracking (they previously fell through to the UA bold),
  account titles 15px/500 instead of relying on weight. Only medium 600s
  remain (wordmark, hero h2, stage kind, prompt-cut index, transport-play) -
  the floor for this design. All web checks green (lint, 41 vitest, build);
  visually verified on a temp :8010 (homepage + season init tab).
- Path-row hierarchy (same day, owner iterations): the clickable path stays
  the SAME size as the account title (owner: "NOT TINY. I SAID SLIGHTLY
  SMALLER!") and only sits darker - `color: color-mix(in srgb, var(--text-dim)
  70%, var(--text))`; `.account-path` no longer pins 12px (it now inherits).

## follow-up (2027-01-01): image safety check (SFW/NSFW scoring)

- The image workflow gains a third step: a safety check over EVERY season
  image (char-* + style-*), writing `image/analysis/safety.json`
  (`safety: {score: int 0-100, rating: safe|suggestive|nsfw, reason}`) with
  the usual `.sha` sidecar so any image change invalidates it. `validate_safety`
  rejects bool/float/out-of-range scores, unknown ratings and empty reasons
  (chat_json retries). The workspace progress bar is now 3 steps for this
  workflow.
- The image tab's details card fetches `image/analysis/safety.json`
  alongside the character/style analysis and renders a SAFETY section: a
  colored Badge (green for `safe`, red otherwise) with the score and the
  reason line. Missing artifacts (projects analyzed before the check existed)
  simply hide the section.
- 475 pytest (new `test_validate_safety_shape_and_range`, reworked progress
  test), ruff/ty/pyrefly/pylint green; web lint/41 vitest/build green.
  Live-verified on bryce-vine/restyled (score 100/safe + reason; reuse path
  logs "safety reused"); the artifact endpoint serves it on the ALREADY
  RUNNING :8000 server (no restart needed for the UI part - the workflow
  itself still needs the owner's restart to run through the server).

## follow-up (2027-01-01): dock autorun checkbox

- New `autorun` signal in `runs.ts` persisted as `socials.autorun` in
  localStorage, default ON. When a staging action finishes, `stageWork`
  calls a private `autoDrain()` that triggers `queueAction(queueRun)`;
  on the 409 "already draining"/"nothing pending" conflicts it refreshes
  the queue and retries once, then surfaces a second failure as
  `queueError`. When autorun is off, staged work waits for the explicit
  run click.
- The checkbox lives in the dock panel head `.run-log-toggles` row (top
  right, next to follow/log) per owner placement, as a third
  `label.run-log-stick`; the clear/run/stop `.row` is unchanged. No
  backend change - frontend only, verified live on a temp server (staged
  image drained without a run click; preference persists per browser).

## follow-up (2027-01-01): colored background for main buttons

- Owner: main buttons must not look gray. The dock transport trio now has
  semantic tinted gradients matching the established primary style:
  run gets `accent` (blue, same as every primary submit), clear gets
  `danger`, stop keeps its magenta - and the stop rule dropped the
  `:not(:disabled)` qualifier so the tint stays on while disabled too
  (the generic `:disabled` opacity dims it instead of falling back to
  gray).
- `button.danger:not(.subtle)` got the same tinted-gradient treatment as
  `button.accent` (new `--bad-strong` token in both themes; `.subtle`
  destructive combos keep the flat quiet look with red text). This also
  colors the confirm/delete destructive buttons everywhere. Only the dock
  trio changed classes (`dock.tsx`: run `accent big ico-btn`, clear
  `danger big ico-btn`).
- The old muddy brick `--bad` (#c25555 / dark #ef7d7d) was rejected by
  the owner; replaced with a cleaner vivid red Radix-style in both
  themes (light `#e5484d` + `--bad-strong #cf3439`, dark `#ff6369` +
  `--bad-strong #e5484d`, `--bad-soft` retuned). The token feeds the
  danger gradient, error text and failed badges, so the whole "bad"
  family got the brighter shade. Verified in both themes.
- Owner: clear is a warning, not a destructive action. New
  `button.warn:not(.subtle)` amber gradient (new `--warn-strong` token);
  the dock clear button switched from `danger` to `warn`. `danger` stays
  reserved for true destructive confirms (delete/confirm). The first
  amber pair was rejected as ugly; `--warn*` now a clean vivid gold:
  light `#d98d00`/`#b87700`, dark `#f5b32b`/`#d99a10`, `--warn-soft`
  retuned. Verified in both themes on a temp server.
- Frontend-only; all web checks green; verified on a temp server in dark
  theme.

## follow-up (2027-01-01): owner three-hue palette (teal/pink/yellow)

- Owner suggested anchors — stop/bad `#cc0066`, warn `#ffff99`,
  run/good `#009999`. FIRST attempt moved the whole `--accent` identity
  to teal; owner: "i didnt ask to change app look, only buttons".
  Reverted `--accent`/`--accent-2`/`--ring`/`--ok` to blue/violet/green
  - the palette is BUTTON-SCOPED: new `--btn-accent`/`--btn-accent-strong`/
  `--btn-accent-glow` tokens (light `#009999`/`#007d7d`, dark
  `#2ec4c4`/`#22a3a3`) drive `button.accent` only. `--stop` merged into
  the `--bad` pink family (light `#cc0066`/`#a80052`, dark
  `#ff4d94`/`#e13178`).
- Warn is the owner's pale yellow in both themes (light `#ffff99`,
  dark `#fbfb9e`); pale yellow cannot carry white text, so a new
  `--on-warn` dark-label token drives `button.warn`, and the warn TEXT
  roles (`.badge.warn`, `p.warn-text`, `.stage-llm`/`.stage-vlm`
  `.stage-kind`) use `color-mix(in srgb, var(--warn) 45%, var(--text))`
  so they stay readable on light-theme surfaces. LEDs/dots keep the raw
  pale yellow. Verified in both themes on a temp server.

## follow-up (2027-01-01): owner button palette v2 (blue/green/amber/magenta)

- Owner replaced the palette anchors: default `#2B80FF`, good/run
  `#2BFF40`, warn/clear `#FFAA2B`, bad/stop `#FF2BEA`. Applied to
  BUTTON RULES only (app chrome keeps the blue/violet identity):
  - The GENERIC `button` rule now carries `--btn-default`
    (`#2b80ff`/`#1e63cf` gradient) with white text + a soft blue glow;
    `button:hover` lifts with `filter: brightness(1.08)` instead of the
    old accent-text tint (blue-on-blue otherwise). `button.subtle`
    stays a flat gray chip and keeps `color: var(--accent)` on hover.
  - `button.accent` (run/good) = neon green `#2bff40`/`#1fe02f`; neon
    green cannot carry white text, so a new `--on-good` dark-label
    token (`#0c3a12`) drives its labels.
  - `--warn` retuned to amber `#ffaa2b` (`--warn-strong #e89416`,
    `--on-warn #4a2c05`); `--bad`/`--stop` retuned to magenta
    `#ff2bea` (`--bad-strong`/`--stop-strong #d81cc6`, softs retuned).
    Same hues in both themes; dark only raises glow/soft alpha.
- Also fixed an owner-input typo in `input[type="file"]::file-selector-
  button`: `color: var(--5ext)` → `var(--text)`.
- Verified via computed styles + screenshot (dark theme) on a temp
  server; lint/vitest/build green.

## follow-up (2027-01-01): palette v2 role cleanup

- Owner: "queue, copy, play, save should use default, not run; topbar
  buttons should be gray as they were before; collapse buttons should be
  subtle, not looking like buttons".
- The `accent` (green) class was removed from secondary actions so they
  fall through to the DEFAULT blue: the workspace `queue` staging button,
  `copy season`, the video `play` transport button, and every save
  button (save config / save text inputs / bible+episode+prompt+caption
  save / settings save). Green `accent` now marks only true primary
  actions: dock `run`, `create project`, `run dlss`.
- `.iconbtn` (topbar theme/settings) got its old gray neumorphic
  treatment back (bg-raised + the two neumorphic shadows); `.iconbtn` and
  `.topbar .statuspill` hovers keep the accent text instead of the
  brightness lift. Topbar chrome stays gray.
- `.dock-toggle` (the run-console open/close chevron) is flat again:
  transparent background, no shadow, dim color, accent on hover - chrome,
  not an action. Card collapse chevrons/watermark toggles were already
  flat and are unchanged.
- Follow-up: the season-head `history` / `artifacts` nav buttons
  (`.head-btn`) got the same gray neumorphic treatment as the topbar
  chips (bg-raised + neutral shadows, dim color, accent on hover); the
  `.active` pressed/inset look is unchanged. Verified via computed
  styles + screenshot.

## follow-up (2027-01-01): palette v3 (darksalmon/lightseagreen/darkred)

- Owner: "style clear/run/stop with darksalmon/lightseagreen/darkred
  (with variants for strong/soft/etc)". Applied in BOTH themes:
  - clear (`button.warn`): `--warn #e9967a` (darksalmon),
    `--warn-strong #c97257`, `--warn-soft rgba(233,150,122,.28/.24)`,
    `--on-warn #43241a` dark label.
  - run (`button.accent`): `--btn-accent #20b2aa` (lightseagreen),
    `--btn-accent-strong #178a83`, glow retuned, `--on-good #083834`
    dark label.
  - stop (`button.stop`): `--stop #8b0000` (darkred),
    `--stop-strong #6b0000`, `--stop-soft rgba(139,0,0,.25/.3)`,
    white label.
- `--bad`/`--btn-default` untouched (magenta / default blue). The warn
  TEXT roles keep their `color-mix(warn 45%, text)` treatment and simply
  inherit the new hue. Verified via computed styles + dark-theme
  screenshot; lint/vitest/build green.

## follow-up (2027-01-01): gpu stage tag gets its own style

- The pipeline stage-kind tags borrowed `--bad` (magenta) for `gpu`
  stages, colliding with the destructive/error role. `.stage-gpu
  .stage-kind` now uses the violet secondary accent family
  (`--accent-2-soft` background + `--accent-2` text) - theme-safe and
  distinct from local (blue), llm/vlm (warn mix), provider (green).
  Verified via computed styles + screenshot.

## follow-up (2027-01-01): image pill lists the safety-check stage

- The workspace stepper's `image` stage list predated the image safety
  check; `STEP_STAGES.image` now lists
  character analysis / style analysis / **safety check** (vlm tag),
  matching the three-step `socials image` workflow. Also bumped
  `.step-stage` line-height 1.3 → 1.5 (owner) for more air between the
  stage lines. The `.step-stages` stack also dropped `width: 100%`
  (owner: big right margin, off-center under the node): the stack now
  shrink-wraps its widest line and the parent's center alignment puts it
  under the pill, while the lines stay left-aligned so the category
  tags keep their clean edge. Verified: node center == stack center.
- Gallery tiles (`.grid > button`, images tab + artifact galleries)
  picked up the strong blue default-button fill when the generic
  `button` rule became colored (owner: they "should not appear as
  default button"). They are flat surface tiles again: `--bg-raised`
  background, normal text color, no gradient/glow/press shadow, accent
  on hover; the selected tile keeps its accent outline ring. Same fix
  covers the artifacts video galleries. Verified via computed styles +
  screenshot.
- Rendered content lists get spacing (owner: "make li items a bit
  spaced"): `ul:not(.hero-eq):not(.stepper):not(.navlist) li + li`
  carries a 4px top margin; the decorative equalizer, the pipeline
  stepper, and the projects nav list keep their own layouts. Verified
  (computed margin-top 4px on analysis-detail items).
- Chrome-style follow-ups (owner: "video-size buttons should be gray"
  and "action buttons should be gray, not blue"):
  - The video-size fit toggles (`.fit-button`, the aria-label "video
    size" group in the view-player card) are gray neumorphic chips
    again (bg-raised + neutral shadows, dim color, accent hover); the
    `.active` accent/inset state is unchanged.
  - Table row action buttons (`.video-table .row-actions .ico-btn` -
    queue run/skip/remove, episode re-render/delete) are gray chips
    like the topbar; the delete-confirm `.stop` state keeps its magenta
    gradient via a higher-specificity rule. Verified via computed
    styles on both surfaces.

## follow-up (2027-01-01): artifacts tab summary section

- The artifacts tab opens with a SUMMARY card: a `video-table` with a
  total row plus one row per top-level subfolder (audio/image/video/...)
  showing file counts and human-readable sizes, computed client-side
  from the existing `GET .../artifacts` `{path, size}` payload - no
  backend change. New local `formatBytes` helper in season.tsx
  (B/KB/MB/GB).
- Also fixed the grouping wart it exposed: files sitting directly in the
  season dir became their own "folder" (e.g. an `artifacts:
  config.json` card); they now group under `root` in both the summary
  and the section cards. Verified live (bryce-vine/restyled: total 37
  files / 21.9 MB, per-folder rows correct).

## follow-up (2027-01-01): settings > ui section (app width)

- New settings card `ui` (after codecs) with one control: `app width`,
  an `input[type=range]` (30%..100%, default 60%) that resizes the app
  content column. It is a browser preference, not project state:
  - new `web/src/ui-width.ts` - persists under `socials.ui-width`
    (localStorage, clamped 30..100), applies `--app-max-width` on
    `<html>`; `App.tsx` restores it on mount.
  - `.app`, `.topbar-inner`, `.dock-bar` and `.dock-panel` now use
    `max-width: var(--app-max-width, 60%)` (was a fixed 1080px), so the
    whole UI - bars included - narrows or widens together.
  - The slider applies immediately (no save round-trip); the card title
    follows the existing collapsible-card pattern.
- Verified live: 60% -> 85% widened column + topbar, reload persisted
  the width on another route, reset to 60%. Frontend checks green.

## follow-up (2027-01-01): run-console progress rows (total / videos / video)

- The run card's progress block is now three rows instead of two, and its
  first row is named `total` (was `overall`):
  - `total` - the whole run chain (unchanged math: completed tasks plus the
    running task's fraction);
  - `videos` - the running workflow's own step counter (`0/18 — e03 done`),
    labelled per workflow by a small plural map (`video`->`videos`,
    `image`->`images`, `caption`->`captions`; unknown names pass through);
  - `video` - NEW, only when the run reports progress INSIDE a step: the
    single item's live percentage (`e03 · 41%`), same inset-track styling.
    Remote providers hand back no mid-job percentage, so the row stays hidden
    for them; the local tela backend does report one.
- Backend: `Progress` / `RunProgress` gain a `step` field and
  `progress.set_detail(fraction, step)` tags the intra-step fraction with the
  step it belongs to. `app/tela.py` passes the episode id when forwarding the
  serve job's percentage, and `app/video.py` resets the fraction and names the
  episode at the start of every local render, so the row identifies the item
  being rendered from its first poll.
- The dock's collapsed bar and the open panel both rendered a stop button for
  an active run, so the expanded console showed two. The bar's stop now only
  renders while the panel is closed (`liveRunBusy && !open`): the panel's
  clear/run/stop row owns the control when open, the collapsed bar keeps it as
  the only escape hatch when closed.
