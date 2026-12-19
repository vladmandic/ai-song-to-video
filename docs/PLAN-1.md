# Plan 1 - project init and audio analysis

status: done (2026-12-19: app/config.py, app/init.py, app/ffmpeg.py, app/llm.py,
app/analyze.py, app/cli.py implemented; all checks + tests pass; verified e2e on
samples/song-californication.mp3 - insights, timecodes, 3 episode mp3s extracted)
scope: TASK.md workflows 1 (initialize project) and 2 (analyze audio)

implementation deviations from plan:

- loudnorm prints its JSON measurement to stderr (av_log), not stdout; the
  ffmpeg wrapper parses stdout+stderr for the JSON block
- ebur128: `ametadata=print:file=-` emits nothing in this ffmpeg build; the
  wrapper instead parses the ebur128 filter's `M:` log lines from stderr
- the openai client appends `/v1` to base URLs that lack a version path, so
  `http://localhost:8080` and `http://localhost:8080/v1` both work
- client submodule also needed real `[project.dependencies]`
  (`urllib3`, `pillow`) - its `cli` package imports both at module level

decisions (confirmed by owner):

- layout: all code in `app/` package, no `src/`; logging via `app/logger.py`
- submodules `client/` and `lyrics/` are imported as packages (uv workspace members), not subprocesses
- every workflow is a standalone module (`python -m app.<name>`) plus thin `socials` orchestrator subcommands
- project root configurable via `--project-root`, default `./project` (gitignored)
- LLM settings live in project config.json; env vars override:
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`
- default LLM endpoint `http://localhost:8080` (openai compatible)
- default video provider/model: **PixVerse V7** (used in workflow 6, PLAN-4;
  client docs/pixverse.md + test/test-pixverse-video.py verify the integration:
  `model="v7"`, reference-to-video via fusion endpoint with `image_references`
  of `{type: subject, ref_name, img_id|image_url}`, max 10 refs; pricing
  ~$0.142/s at 1080p). kie.ai muse-video-2 superseded as default.
- episode shape: ~15s target, single model call producing one video; the
  episode prompt describes 3-5 sequences internally (no clip concat step)
- character consistency: character image is passed to the video model as a
  reference image (type `subject`) along with a short description in the prompt
- account config covers multiple platforms; no per-platform splitting in PLAN-1
- prompts are reviewable artifacts: workflow 6 never regenerates prompts
  without `--force`
- cost tracking: per-season `video/manifest.json` (job id, model, credits,
  timestamp, status per clip) written by the video workflow (PLAN-4)
- failure isolation: video generation records per-episode status and resumes
  only failed units from the manifest (PLAN-4)
- tests: all tests live under `tests/` and run with pytest (dev dependency);
  each workflow's pure functions (validation, JSON parsing, timecode math)
  get unit tests; ffmpeg/LLM/network touches stay in integration or manual
  verification
- minimal submodule edits are acceptable for packaging metadata (client and
  lyrics)
- naming: account and season names are regex-validated `[a-z0-9_-]+` (lowercase
  alphanumeric + `_`/`-`); violators fail with a clear error at init
- source audio is renamed to `<account>-<season>-song.<ext>` when copied into
  `audio/`; the original song name is recorded in the season config
- provider API keys are env-only: config.json stores references (e.g.
  `PIXVERSE_API_KEY`), never the secret value itself
- no --dry-run mode for analyze; --preview (video) and manual runs suffice
- LLM access uses the official `openai` python package pointed at the custom base URL
- timecode validation: ask LLM for N segments; on invalid JSON, duplicates, or
  out-of-range values retry up to 3 times, then fail with a clear log error
  (no uniform-split fallback)
- configured per-episode duration is a target (approximate, +/- tolerance),
  not a hard cap
- extracted episode files: `audio/<episode>-<from>-<to>.mp3` with
  `<episode>` = `e01`-`e99` and `<from>`/`<to>` = zero-padded HHMMSS timestamps
  (sortable lexicographically), e.g. `e01-000123-000145.mp3`
- `init` pings the LLM endpoint and warns (non-fatal) if unreachable
- season selection is explicit: `init` requires `--season sNN`; no auto-pick
- all config.json files carry a `"version": 1` field; loading validates the
  version and fails with a clear error on unknown versions
- `init` and `analyze` check for `ffmpeg` on PATH up front and fail with a
  clear error when missing
- analysis artifacts go in `audio/analysis/` (spec_full.png, loudnorm.json,
  ebur128.txt, insights.json, episodes.json); extracted episode mp3s stay
  directly in `audio/`
- `episodes.json` is a contract for later workflows; each entry holds:
  episode id, start/end seconds (float), output filename, original timecode
  string. Prompt workflow (PLAN-3) splits each episode's [start, end] into
  3-5 internal sequence timecodes; video workflow (PLAN-4) consumes the
  episode entry as one single generation call
- stream-copy (`-c copy`) cuts drift from codeframe boundaries: after
  extraction, `ffprobe` each output and log a warning when the actual length
  deviates > 2s from requested (warn, do not fail)
- idempotent reruns: analyze reuses `insights.json` when newer than the source
  audio and skips re-extracting episode mp3s already listed in `episodes.json`;
  `--force` redoes everything. `init` errors when the season already exists
  unless `--force`
- client submodule: accepted one-time exception edit of `client/pyproject.toml`
  for packaging metadata only (`[build-system]`, uv build backend,
  `module-name = "cli"`, real `[project.dependencies]`) so it works as a uv
  workspace member; no logic changes

open question: none

## steps

### A. packaging skeleton

1. add `[tool.uv.workspace] members = ["client"]`; depend on `client` as a path dependency so `import cli` works
2. create `app/__init__.py`; point builds and tooling at `app` (uv_build `module-name = "app"`, ruff `src = ["app"]`, pyrefly `project-includes = ["app"]`)
3. `[project.scripts] socials = "app.cli:main"` (orchestrator entrypoint)

### B. config model (`app/config.py`)

4. dataclasses + JSON load/save for three config levels:
   - `project/config.json`: main config (llm endpoint, model, api key source)
   - `project/<account>/config.json`: account config (account name, defaults)
   - `project/<account>/<season>/config.json`: season config (video provider, model, resolution, aspect ratio, episode count, episode duration, theme/plot hint, season `sNN`, song name)
5. season (`s01`-`s99`) and episode (`e01`-`e99`) id helpers with validation

### C. workflow 1 - initialize project (`app/init.py`)

6. CLI: account name, season pick/next, audio file, character image, optional style image, episode count + durations, video model info, theme hint
7. creates the folder tree `audio/ prompt/ image/ video/` and writes all three config.json files; copies provided media into `audio/` and `image/`
8. runs standalone (`python -m app.init`) and as `socials init`

### D. workflow 2 - analyze audio (`app/ffmpeg.py`, `app/analyze.py`)

9. `app/ffmpeg.py`: typed subprocess wrapper; all logging through `app/logger.py`; no asserts or prints
10. `app/analyze.py` produces in `<season>/audio/`:
    - `spec_full.png` (showspectrumpic, 1536x512 magma combined log legend)
    - `loudnorm.json` (loudnorm I=-16 TP=-1.5 LRA=11 print_format=json)
    - `ebur128.txt` (ebur128=peak=true, ametadata print of lavfi.r128.M)
11. sends telemetry + spectrogram-derived facts to the LLM for genre, mood, tempo, key, energy, notable sections/transitions; saves `insights.json`
12. requests per-episode from-to timecodes honoring configured episode count and durations; validates them against total track duration; saves `episodes.json`
13. extracts each segment: `ffmpeg -y -i <song> -ss <start> -to <end> -c copy episodes/e<NN>.mp3`
14. runs standalone (`python -m app.analyze`) and as `socials analyze`

## verification

- `uv run ruff check`, `uv run ruff format --check`, `uv run ty check`, `uv run pyrefly check` all pass
- `uv run python -c "from cli import Client"` confirms submodule import
- manual end-to-end with repo samples: `socials init` (song-californication.mp3, char-cartoon.jpg), then `socials analyze`; check spec_full.png, loudnorm.json, ebur128.txt, insights.json, episodes.json, and N episode mp3s with expected durations

## out of scope (later plans)

- workflow 3: run audio asr (PLAN-2, lyrics submodule)
- workflow 4: analyze image (PLAN-2 or PLAN-3)
- workflow 5: generate prompts (PLAN-3)
- workflow 6: generate video (PLAN-4)