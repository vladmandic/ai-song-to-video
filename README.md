# socials

Episodic music video generator: turns one song into a season of short episode video clips for social accounts. A song is analyzed (loudness, spectrogram, optional vocal/lyric extraction), split into episode segments, and each segment becomes a short generated video matched to the music with specified style and character using a generated prompt.

Then the original audio is reattached and the result compressed to AV1.
A CLI, REST API and Web client manage the whole pipeline.

## requirements

- Python >= 3.13 with [uv](https://docs.astral.sh/uv/)
- [ffmpeg](https://ffmpeg.org/) on PATH
- An OpenAI-compatible LLM endpoint (default `http://localhost:8080`) with
  vision support for workflow 4
- A media provider account (pixverse is what the test project uses; other
  providers are available through the `client/` submodule)
- For lyric extraction (`asr`): demucs + qwen3-asr (installed with `uv sync`;
  torch is only imported when an asr step actually runs)
- For the web client: Node.js + npm

## setup

```bash
uv sync                       # create .venv and install all dependencies
git submodule update --init   # client/ and lyrics/ submodules
```

## quick start

```bash
# 1. initialize a season (song + character image live on this machine)
uv run socials init --account myacc --season s01 \
  --audio path/to/song.mp3 --image path/to/character.jpg \
  --episodes 8 --episode-duration 15

# 2. run the pipeline steps in order
uv run socials audio          --account myacc --season s01   # segments from the song
uv run socials image          --account myacc --season s01   # character/style bible
uv run socials prompts        --account myacc --season s01   # per-episode video prompts
uv run socials caption        --account myacc --season s01   # social post captions
uv run socials video          --account myacc --season s01   # generate the episodes

# preview first (only episode e01, 480p) before spending on everything:
uv run socials video --account myacc --season s01 --preview
```

Optional: `uv run socials asr --account myacc --season s01` extracts vocals
and aligned lyrics so prompts can include lip-sync hints.

## commands

| command | what it does |
| --- | --- |
| `init` | create project + season layout, copy song/images |
| `audio` | loudness/spectrogram analysis + LLM-picked episode segments |
| `asr` | voice separation + transcription (vocals + lyrics) |
| `image` | character "series bible" + style analysis from images |
| `prompts` | per-episode video prompts (sha-verified, `--force` to redo) |
| `caption` | platform-ready post captions per episode |
| `video` | provider video generation, audio re-mux, AV1 compression |
| `serve` | REST API + web UI |

`socials <command> --help` lists per-command options. Every step is also
runnable standalone as `python -m app.<name>` and is idempotent: completed
work is skipped, failed or stale work is retried.

## web UI

Build the client once, then everything is served by a single process:

```bash
cd web && npm install && npm run build && cd ..
uv run socials serve          # open http://127.0.0.1:8000
```

For development, run `npm run dev` in `web/` alongside `socials serve`
(the dev server proxies `/api` to port 8000).

The UI shows every artifact's state per season, triggers each workflow with
options (force, preview, episode filter), inspects prompts/captions per
episode — including the exact JSON request sent to the video provider — and
plays finished videos.

## configuration

- Project settings live in `project/<account>/config.json` and
  `project/<account>/<season>/config.json` (provider, model, episodes...).
- LLM endpoint resolution: project config first, then env overrides:
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`.
- Provider keys via environment (e.g. `PIXVERSE_API_KEY`).
- API auth is off by default; set `SOCIALS_API_KEY` to require a bearer
  token on all endpoints except `/health`.

## project layout

```
project/
  <account>/<season>/
    audio/    source song, analysis, episode segments
    prompt/   per-episode prompts + captions
    image/    character/style images
    video/    finished <season>-<episode>-<account>-<song>.mp4 + manifest.json
```

The song audio is never uploaded to the video provider: the original mp3
segment is re-muxed onto the generated video afterward, and the output is
compressed to AV1 (nvidia nvenc when available, otherwise SVT-AV1).

## audit trail

Every LLM call is captured next to its workflow outputs as
`llm-request-*.json` / `llm-response-*.json` (raw responses, before parsing;
base64 images replaced by a byte-count note). Video submissions are captured
as `<season>-<episode>.request.json` and referenced from
`video/manifest.json`.

## development

```bash
uv run ruff check && uv run ruff format --check app tests
uv run pytest -q
uv run ty check && uv run pyrefly check
cd web && npm test && npm run build
```

See `AGENTS.md` for contributor guidance and `docs/` for the specification
(`TASK.md`) and implementation plans (`PLAN-<n>.md`).