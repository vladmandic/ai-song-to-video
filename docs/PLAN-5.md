# Plan 5 - api server and web client

status: done - implemented in app/server.py + app/api_models.py (/api/v1, run
registry with runs.json mirror, bearer auth) and web/ (Vite+Preact+TS signals,
neumorphism CSS, vitest); single-process serving of web/dist verified.
scope: TASK.md workflow 8 (create api server) and 9 (create client interface);
depends on PLAN-1 + PLAN-2 (done) and PLAN-3 + PLAN-4 (prompts, caption, video)

decisions carried over from PLAN-1..PLAN-4:

- all python code in `app/`; logging via `app/logger.py`; no asserts or prints
- every step is a standalone module plus a thin `socials <step>` subcommand
- checks: ruff, ty, pyrefly, pytest; all scoped to `app/`
- workflows are already independently runnable as `python -m app.<name>` and as
  `socials <name>`; the API server reuses the same module functions, not a
  parallel implementation

proposed defaults for this plan (flag any you want changed):

- **no background-job infrastructure**: no redis/celery/queue. every workflow
  run executes in-process as an asyncio task; job state lives in memory and is
  mirrored to `project/runs.json` so a restart shows what ran (a run that was
  in-flight at restart is reported `lost`, the workflow itself stays
  idempotent and can be re-triggered)
- **API auth off by default** (localhost tool): optional bearer token via
  `SOCIALS_API_KEY` env; when set, all endpoints except `/health` require it
- **web stack (confirmed by owner 2026-12-19): Vite + Preact + TypeScript**
  (preact + @preact/signals for reactivity); plain CSS with neumorphism design
  tokens - no UI framework, no Tailwind. Chosen over React for the smaller
  bundle/dependency footprint while keeping declarative rendering for run
  polling and tables
- **one server process serves both the API and the built web client**
  (production mode); dev mode uses the Vite dev server with a proxy

facts verified in repo:

- workflow entry points today: `app/init.py`, `app/analyze.py`, `app/asr.py`,
  `app/analyze_image.py` (`run_asr(...)` orchestrator), and PLAN-3
  `app/prompts.py` / PLAN-4 `app/caption.py` + `app/video.py`
- long-running units: demucs separation (ASR, minutes on cpu) and video
  generation (pixverse `poll_timeout` default 600 s per episode) - both must
  be async-job endpoints, not blocking requests
- per-episode rerun semantics (skip completed / retry failed / stale on
  `prompt_sha256` mismatch) already exist for PLAN-4 video; workflow functions
  are idempotent by design, which is what makes `runs.json` + re-trigger safe
- ffmpeg/llm errors surface as typed exceptions (`FfmpegError`, `LlmError`) -
  the server maps these to HTTP 4xx/5xx per run failure

## steps

### A. workflow 8 - api server (`app/server.py`, `app/api_models.py`)

1. dependencies: `uv add fastapi uvicorn`; `uv add --dev httpx` (TestClient);
   everything else reuses existing workflow modules
2. `app/api_models.py`: pydantic request/response models for every endpoint -
   create-project, create-season, run requests `{workflow, force?, episodes?,
   preview?, device?, episodes_count?, ...}`, run status `{id, workflow,
   account, season, status: queued|running|succeeded|failed|lost, started_at,
   finished_at, error}`, plus read models for season detail (config, analysis
   presence, episode list with boundaries + duration, image files, prompt and
   caption file presence, manifest entries, existing video files)
3. run lifecycle: `POST /projects/{account}/seasons/{season}/runs` validates
   the workflow name + options, then schedules an asyncio task that calls the
   workflow module directly; a `RunRegistry` (in-memory dict + `runs.json`
   mirror written after every state change) tracks it; per-season asyncio lock
   - a second run for the same season while one is running returns HTTP 409
4. endpoints (all under an `/api/v1` prefix - versioned from day one,
   suggestion accepted 2026-12-19, so future breaking changes do not strand
   the web client):
   - `GET /health` - server + LLM ping (non-fatal, same soft-check as init)
   - `GET/POST /projects`, `POST /projects/{account}/init`,
     `POST /projects/{account}/seasons` - covers workflow 1 (project + season
     creation from request fields: name, season id, song path, char/style
     image paths, episodes count, episode duration, model info, theme hint);
     file intake via existing copy helpers once the uploaded/copied path is
     known (initial cut: paths on the server's filesystem, not multipart
     upload - multipart is a follow-up if needed)
   - `GET /projects/{account}` and
     `GET /projects/{account}/seasons/{season}` - season detail read model
     (workflow outputs presence + parsed `insights.json`, `episodes.json`,
     `character.json`, `style.json` where valid)
   - `GET .../status` - single aggregated season-status endpoint (suggestion
     accepted 2026-12-19): per-artifact state (analysis, asr, image analysis,
     prompts, captions, video manifest entries with per-episode status) in one
     round trip; read-model logic stays server-side in pydantic, not
     duplicated in TS
   - `POST .../runs` + `GET .../runs` + `GET .../runs/{id}` - trigger and poll
     workflows 2-7 (`analyze`, `asr`, `analyze-image`, `prompts`, `caption`,
     `video`) with per-run options (`force`, `episodes`, `preview`, `device`)
   - `GET .../captions/{episode}`, `GET .../prompts/{episode}` - raw file text
     for preview in the client
   - `GET .../videos`, `GET .../videos/{file}` - manifest list + video bytes
     served via `FileResponse` for playback
   - `GET /projects/{account}/seasons/{season}/image/{kind}/{name}` and
     `.../audio/...` - char/style images + segment mp3 listing (static-ish
     `FileResponse`, path-validated against the season dir, no traversal)
5. error mapping: `LlmError`/`FfmpegError`/`AsrError`/config errors -> the run
   is marked `failed` with the message (surfaced through `GET /runs/{id}`);
   synchronous validation errors on POST bodies -> 422 (pydantic); unknown
   season/account/config mismatch -> 404; season busy -> 409; auth -> 401
6. `socials serve [--host H] [--port P] [--reload]` + standalone
   `python -m app.server`; uvicorn entry; optional bearer-token middleware
   when `SOCIALS_API_KEY` is set
7. production static mount: if `web/dist` exists, mount it at `/` as StaticFiles
   (index.html fallback) so the built client ships with the server; dev mode
   relies on the Vite proxy instead
8. pytest tests under `tests/`: run registry state transitions (queued ->
   running -> succeeded/failed/lost-on-load), 409 busy behavior, pydantic
   request validation, path-traversal rejection, run trigger wiring with
   workflow functions monkeypatched (no ffmpeg/network in tests)

### B. workflow 9 - web client (`web/`, Vite + Preact + TypeScript)

9. scaffold `web/` via `npm create vite@latest` (preact-ts template, signals
   variant); add `web/.gitignore`, pin lint/format via the template defaults
   (eslint); `web/` is NOT part of the uv workspace and keeps its own
   package.json
10. neumorphism design system in plain CSS: neutral light palette background,
    soft dual-direction shadows (light top-left / dark bottom-right), pill
    buttons, inset inputs; shared components: `Card`, `Button`, `Badge`,
    `ProgressPanel`, `FileList`; consistent focus + reduced-motion handling
11. typed API client `web/src/api.ts` mirroring `app/api_models.py` (hand-sync
    for now); run polling helper (`GET /runs/{id}` with backoff)
12. views (client-side routing kept minimal - a small state-driven view
    switcher, no router library unless it proves necessary):
    - Projects: list accounts, create project + season forms (workflow 1
      fields), trigger `init` run with polling
    - Season workspace: status panel showing the state of each artifact
      (analysis, asr, images+image analysis, prompts, captions, videos) and a
      run button per workflow with its options (--force, preview, episodes
      filter, device for asr); live run progress via the run registry
    - Episode inspector: prompt file + caption text with regenerate (force)
      action; audio segment + char/style image preview
    - Video gallery: manifest table (episode, status, request id, credits,
      timestamps, error) + inline `<video>` playback of finished mp4s;
      retry-failed shortcut
    - Global: run history drawer fed by `runs.json` (queued/running/failed/
      lost states, error text)
13. dev wiring: Vite dev server proxies `/api` (incl. `/api/v1`) ->
    `http://localhost:8000` (configurable); `npm run build` outputs `web/dist`
    which step 7 mounts;
    document both flows in `web/README.md` and root `AGENTS.md`
14. tests: vitest unit tests for the API client (fetch mocking) and run-status
    mapping; manual e2e checklist lives in this plan (create project -> run
    analyze -> prompts -> preview video -> playlist playback)

### C. shared changes

15. register `serve` in the `app/cli.py` dispatcher + HELP text
16. dependency hygiene: fastapi/uvicorn in runtime deps, httpx as dev dep
    (`uv add --dev`); `web/` tooling stays npm-side; checks stay scoped to
    `app/` (pyrefly/ruff exclude `web/` by not matching python there anyway)

### D. docs

17. update `docs/README.md` index with PLAN-5; set this file's status when
    started/done; sync `docs/TASK.md` notes if implementation deviates;
    update root `AGENTS.md` once `web/` exists

## open questions (defaults above apply unless answered otherwise)

- run persistence model: in-memory registry + `runs.json` (proposed) vs a
  durable queue - proposed default assumes single-user local usage
- file intake for workflow 1 through the API: filesystem paths (proposed) vs
  multipart upload in phase one
- API auth: token-off-by-default (proposed) vs always-on
- ~~framework for workflow 9~~ - resolved 2026-12-19: Vite + Preact +
  TypeScript (signals), per owner

## verification

- `uv run ruff check && uv run ruff format --check app && uv run pytest -q &&
  uv run ty check && uv run pyrefly check` all pass
- `cd web && npm run build` succeeds; `npm run dev` + `socials serve` dev flow
  works with the proxy
- manual e2e through the API only: create project/season -> run analyze ->
  prompts -> caption -> video --preview -> poll runs -> view manifest and
  play the mp4 - without touching the CLI
- web client covers the same end-to-end path in a browser