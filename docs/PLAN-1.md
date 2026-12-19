# Plan 1 - project init and audio analysis

status: planned
scope: TASK.md workflows 1 (initialize project) and 2 (analyze audio)

decisions (confirmed by owner):

- layout: all code in `app/` package, no `src/`; logging via `app/logger.py`
- submodules `client/` and `lyrics/` are imported as packages (uv workspace members), not subprocesses
- every workflow is a standalone module (`python -m app.<name>`) plus thin `socials` orchestrator subcommands
- project root configurable via `--project-root`, default `./project` (gitignored)
- LLM settings live in project config.json; env vars override:
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`
- default LLM endpoint `http://localhost:8080` (openai compatible)
- default video provider/model: kie.ai muse-video-2 (used in later plans)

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