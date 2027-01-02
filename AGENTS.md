# Agents Instructions

Guide for AI agents (and humans) working in this repository. Read this before making changes.

## Repository overview

`socials` is an episodic music video generator: it turns songs into short episodic
music video clips for multiple social accounts. The spec lives in
[docs/TASK.md](docs/TASK.md); implementation plans live in `docs/PLAN-<n>.md`
(index: [docs/README.md](docs/README.md)).

Structure:

- `app/` - all application code (single `app` package built with uv_build, `module-root = "."`).
  - `app/logger.py` - the only logging module. Use its `log` object everywhere.
  - `app/cli.py` - `socials` dispatcher: `init`, `audio`, `madmom`, `image`,
    `asr`, `guides`, `prompts`, `caption`, `video`, `dlss`, `finalize`,
    `rename`, `serve` subcommands; each workflow module also runs standalone
    as `python -m app.<name>`.
  - `app/server.py` + `app/api_models.py` - FastAPI REST server under `/api/v1`
    (run registry mirrored to `project/runs.json` + per-run logs in
    `project/runs/<run-id>.log`; optional bearer auth via `SOCIALS_API_KEY`;
    uploads, settings/config editing, artifact viewers, SSE run events,
    dashboard, season copy, zip export; mounts `web/dist` at `/` when present).- `app/tela.py` - local video-render backend (docs/PLAN-10.md): renders on
  this machine for seasons whose config sets `video_backend: "local"`; the
  `tela_mode` field picks `serve` (default: one `tela serve` daemon per run,
  episodes submitted to its `/v1/videos` API) or `render` (a `tela render`
  process per episode); the online default keeps using `client`.  - `app/guides.py`, `app/prompts.py`, `app/caption.py`, `app/video.py`,
    `app/dlss.py`, `app/finalize.py` - guides (season bible + per-episode
    guidelines with baked per-episode tweak values), per-episode prompt
    generation (consumes the guides), per-episode captions, provider video
    generation into `video/raw/`, the optional dlss enhancement step (runs
    the `dlss` submodule over the raw renders in place, preserving the
    provider original as `<name>.provider.mp4`; options in the season config
    `dlss_*` fields), and the finalize workflow: 7b audio re-mux + 7c
    compression (codec family + hw + quality from the project settings) + 7d
    full-season concat (manifest at `<season>/video/manifest.json`).
- `app/madmom.py` - beat/downbeat analysis workflow (`socials madmom`):
  runs the `madmom/` submodule analysis on the season song, writes
  `<season>/audio/analysis/madmom.json`; `analyze` (episode cut snapping) and
  `prompts` (beat/drop telemetry) consume it when the song sha matches, and
  fall back to their pre-madmom behavior otherwise.
- `web/` - web client: Vite + Preact + TypeScript (signals), plain-CSS neumorphism.
  Not part of the uv workspace; own `package.json` (pnpm: `pnpm install`,
  `pnpm run dev`, `pnpm run build`, `pnpm test`). Dev mode proxies `/api`
  to `:8000`.
- `client/` - git submodule: unified media-generation client (providers: kie, fal, luma, pixverse, byteplus, vidlab, higgsfield, runware, seeapi). Package name is `cli`. Has its own `AGENTS.md`, `pyproject.toml`, and `venv/` conventions.
- `lyrics/` - git submodule: voice separation (demucs) and lyrics extraction (qwen3-asr, gemini). Has its own `AGENTS.md` and venv conventions.
- `madmom/` - git submodule (Echonos-Madmom): rewritten madmom library plus a
  `src/analysis.py` analysis layer (beat/downbeat tracking, rms energy, drop
  detection, onsets). Packaged as the `echonos-madmom` uv workspace member
  (top-level modules `src` + `madmom`); the vendored `madmom` ships prebuilt
  Cython `.so` files - after a fresh clone build them with
  `cd madmom && uv pip install cython numpy setuptools wheel && ./build_cython.sh`.
- `dlss/` - git submodule: DLSS-style video enhancement pipeline
  (NeuralRender denoise/sharpen, FrameGen interpolation, SuperRes upscaling;
  models auto-download from HuggingFace `SD-Next/DLSS`). uv workspace member
  (top-level module `dlss` + `src` pipeline library); its `src/` is part of
  the merged `src` namespace (no `__init__.py` - import subclasses from
  `src.<module>` directly).
- `samples/` - example audio and character/background images for testing.
- `docs/` - TASK.md, PLAN-<n>.md files, docs index.

## Environment

- Python >= 3.13, managed exclusively by **uv**. The venv is `.venv`.
- Never create the venv with `python -m venv`; use `uv venv`.
- Dependencies are declared in `pyproject.toml` and managed with `uv add` / `uv remove` / `uv sync`.
- There is no `src/` directory. All app code lives in `app/`.
- ffmpeg must be available on PATH for audio analysis workflows.

## Commands

Always run from the repository root:

```bash
uv sync                       # sync environment from lockfile
uv add <pkg>                  # add runtime dependency
uv add --dev <pkg>            # add dev dependency (ruff, ty, pyrefly already present)
uv run <cmd>                  # run any command inside the project environment
source .venv/bin/activate     # manual activation, if needed
```

The `madmom` submodule needs its Cython extensions built once per machine
(see its entry in the structure list above); `uv sync` does not rebuild them.

### Checks

All checks are scoped to `app/` only (pylint also covers `tests/`); `client/`
and `lyrics/` manage their own linting and are excluded via `extend-exclude`,
`[tool.ty.src]`, `project-includes`, and pylint's `ignore-paths`. Run all of
them after every change:

```bash
uv run ruff check
uv run ruff format --check app tests
uv run pytest -q
uv run ty check
uv run pyrefly check
uv run pylint app tests
```

Pylint config lives in `[tool.pylint.*]` in `pyproject.toml`; the `disable`
list documents why each suppressed check stays off (conventions of this repo).
Note: pylint 4.x has no `per-file-ignores` option - test files suppress their
pytest-fixture noise with module-top `# pylint: disable=` pragmas.

Web client checks (from `web/`): `pnpm run lint` (eslint, flat config),
`pnpm test` (vitest), and `pnpm run build` (type-checks with tsc + bundles to
`web/dist`). `tsc` is TypeScript 7 (native, `@typescript/native`); the
`typescript` package is aliased to `@typescript/typescript6` because
typescript-eslint needs the TS 6 API. The `build` script's `tsc --noEmit`
resolves to the TS 7 compiler.

Auto-fixes when needed: `uv run ruff check --fix app` and `uv run ruff format app`.

## Coding rules

- All code goes in the `app` package; keep modules small and independently
  executable as workflow steps (`python -m app.<name>`) plus orchestrator subcommands.
- Logging: always use `from app.logger import log` (or `app.logger.init()` once at
  entrypoints). **No `print`, no `assert`** for runtime behavior or validation -
  raise exceptions or log errors instead. Message format:
  `ACTION: key=value ...` - start every message with its module's ACTION tag
  (`Cli:`, `Audio:`, `Image:`, `Video:`, `Dlss:`, ...), quote string values in
  single quotes, and log values as key=value pairs (no sentence style); put
  actionable hints (e.g. `run asr first`) in the same terse style. The
  `ProjectFilter` in `app/logger.py` stamps `project='<account>/<season>'`
  right after the ACTION tag automatically: `config.load_season_config` tags
  the context (via `app.logger.set_project`), so threads that never load a
  season config (e.g. video pool workers) must tag it themselves.
- Tests: all tests live under `tests/` and run with pytest; pure logic gets
  unit tests, provider/ffmpeg/network work stays in manual or integration runs.
- Type everything (ty and pyrefly must pass). Prefer dataclasses + explicit
  validation at JSON boundaries over untyped dicts.
- Line length 120; ruff rule set: E, W, F, I, B, UP, SIM, RUF (see `pyproject.toml`).
- Season ids are any `[a-z0-9_-]+` name (e.g. `s01`, `full`); episode ids are
  `e01`-`e99`; output video naming is `<season>-<episode>.mp4` (account +
  song are implied by the season directory).
- LLM access: OpenAI-compatible API, default base URL `http://localhost:8080`.
  Settings resolve from project `config.json` first, then env overrides
  (`SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`).
- Video generation uses the `client` submodule; the test project uses pixverse
  (`v7`, 1080p, 9:16). `provider: "vidlab"` seasons render with the vidlab
  reference models (magi-2, seedance-2.6(-flash), wan-4-preview/prime,
  muse-video-2(-enhanced), pixverse-v7, kling-4.0 - PLAN-11);
  prompt tokens
  `@character`/`@sound`/`@vocals` are rewritten to vidlab's positional
  `@Image 1`/`@Audio 1`/`@Audio 2` on the wire only. Song audio is never
  uploaded to the provider - the original mp3 segment is re-muxed onto
  generated video after the fact (7b).
  `provider: "kie"` seasons render with the KIE market models
  (`magi-2/reference-to-video`, `muse/video-2-0`,
  `pixverse-v7/reference-to-video`, `kling-4.0/reference-to-video`,
  `happywan/video`/`video-prime`; per-model caps in `cli.kie.MODEL_LIMITS`,
  prompt tokens rewritten per model as with vidlab); Kie has no seedance
  family - `wan-4-preview`/`prime` map to `happywan/video`/`video-prime`.
  Seasons with `video_backend: "local"` bypass `client` and render with the
  `tela` binary via `app/tela.py` (serial, one GPU).

## Project data layout

Generated projects live under a `--project-root` (default `./project`, gitignored):

```
project/
  config.json                    # main config (LLM info)
  <account>/
    config.json                  # account config
    <season>/                    # any season id (s01, full, ...)
      config.json                # season config (model, episodes, prompt hints, instructions)
      audio/                     # source audio, analysis, episode segments
      prompt/                    # per-episode prompt files
      image/                     # character + style images
      video/                     # final media <season>-<episode>.mp4
```

## Working with submodules

- Treat `client/`, `lyrics/`, `madmom/`, and `dlss/` as separate projects; do
  not edit them from this repo without a clear need, and follow their own
  `AGENTS.md` when you do.
- Read submodules read-only for integration questions by default.
- `client/` will be wired in as a uv workspace member (PLAN-1, phase A).
- `lyrics[asr]` is a required dependency (torch/demucs/qwen3-asr live in the
  project venv); the ASR workflow imports it directly - do not shell out to a
  separate lyrics venv.
- `madmom/` is a uv workspace member (`echonos-madmom`, PLAN-6) providing
  `src.analysis` + the vendored `madmom` package; `src` is a namespace package
  shared with `lyrics` and `dlss` (no `__init__.py` in any of the three
  `src/` dirs - never add one, or a regular package shadows the merged
  namespace).
- `dlss/` is a uv workspace member (PLAN-7) providing the top-level `dlss`
  module; `app/dlss.py` drives it over the raw renders between the video and
  finalize steps.

## Documentation maintenance

- Update `docs/PLAN-<n>.md` as work progresses: adjust the `status:` field
  (`planned`, `in-progress`, `done`) and record deviations from the plan.
- When a plan completes, set `status: done` and add a one-line summary.
- Keep `docs/README.md` index and `AGENTS.md` in sync with structural changes.
- `README.md` (repo root) documents the user-facing workflow steps and
  requirements: EVERY new/changed workflow step (or CLI/requirement change)
  must get a matching README.md section in the same change - do not forget
  it; it is as easy to miss as the plan/status updates.