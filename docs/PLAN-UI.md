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
