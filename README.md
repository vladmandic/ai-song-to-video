# socials

Episodic music video generator: turns one song into a season of short episode video clips for social accounts.

Then the original audio is reattached and the result compressed to AV1.
A CLI, REST API and Web client manage the whole pipeline.

## Workflow

### Init

- Initializes a new project and season layout
- Converts the source song (`--audio`) or extracts the audio track from a
  source video (`--video`, kept for episode video cuts) and normalizes
  character/style images to the season directories
- Episode count is explicit (`--episodes N`) or derived from the song length
  and target episode duration (`--episodes auto`)

### Audio

- Extracts file metadata and probes the song duration/tagging
- Performs spectrogram, CQT spectrogram, waveform, loudness (EBU R128)
  and stereo/spectral telemetry analysis
- Asks the LLM for music insights (genre, mood, tempo, key, sections) and
  for the most engaging episode segments (skipped for `--episodes auto`
  seasons, which tile the whole track deterministically: contiguous spans
  from 0 to the end, no gaps)
- Detects cut points (spectral-flux onsets in the audio, frame-difference
  scene cuts in the source video when present) and snaps each episode
  boundary onto the nearest cut within ±30% of the episode duration so
  episodes start on energy/scene changes, not mid-sample
- Stream-cuts the episode segments (audio, plus video segments when the
  season started from a video)

### Madmom

- Deterministic beat/downbeat analysis of the season song via the
  `madmom/` submodule (Echonos-Madmom): RNN+DBN beat tracking, BPM and
  time-signature estimation, RMS energy, and drop detection (~20-30s
  per song, CPU only - no LLM, no provider credits)
- Writes `audio/analysis/madmom.json`, keyed by song sha like the other
  analysis artifacts
- Optional step: `audio` merges its beats into the cut-point pool and
  snaps episode starts onto bar boundaries when the grid looks plausible;
  `prompts` merges bpm/bar-length/drop telemetry into the LLM insights.
  Without the artifact both steps behave exactly as before

### ASR

- Separates the vocal stem (Demucs)
- Transcribes the lyrics (Qwen3-ASR), with an optional forced-alignment
  pass (`--align`) producing word-level timestamps (Qwen3-ForcedAligner)

### Image

- Analyzes character and style images to create a "series bible" for the
  season

### Prompts

- Uses hints, audio, lyrics, and image analysis to inform prompt generation
- Generates season and episode summaries
- Generates per-episode video prompts with clip-relative timecodes; lyric
  cues serve as imagery clues, lip-sync moments (`@character`), and diegetic
  on-screen text
- Optional `@sound` token guidance so prompts steer the model with the episode's
  original song segment

### Caption

- Generates platform-ready social post captions for each episode
  (optional verbatim hashtags via `--tags`)

### Video

- Generates the episodes with the media provider (parallelized); provider
  concurrency-limit errors are retried with backoff instead of failing the
  episode
- Optionally sends each episode's song segment as a
  reference audio (`@sound`)
- Re-muxes the original audio segment onto each generated video
- Compresses the result to AV1 (nvenc when available, else SVT-AV1) and
  tracks progress in the video manifest
- Concatenates all finished episode videos into a single `<season>-full.mp4`
  carrying the original song track aligned from t=0 (rebuilt automatically
  when any episode or the song changes)

### Serve

- Start API and web UI server

## Requirements

- Python >= 3.13 with [uv](https://docs.astral.sh/uv/)
- [ffmpeg](https://ffmpeg.org/) on PATH
- An OpenAI-compatible LLM endpoint (default `http://localhost:8080`) with
  vision support for workflow 4
- A media provider account (pixverse is what the test project uses; other
  providers are available through the `client/` submodule)
- For lyric extraction (`asr`): demucs + qwen3-asr (installed with `uv sync`;
  torch is only imported when an asr step actually runs)
- For beat analysis (`madmom`): the `madmom/` submodule's prebuilt Cython
  extensions must match your platform/Python (rebuild once per machine,
  see Setup)
- For the web client: Node.js + npm

## Setup

```bash
uv sync                       # create .venv and install all dependencies
git submodule update --init   # client/, lyrics/ and madmom/ submodules
```

*Optional*: build the madmom Cython extensions once per machine (the vendored prebuilt binaries may not match your platform/Python):

```bash
cd madmom && uv pip install cython numpy setuptools wheel && ./build_cython.sh && cd ..
```

## Quick Start

```bash
# 1. initialize a season (song + character image live on this machine)
uv run socials init \
  --account myacc --season s01 \
  --audio path/to/song.mp3 --image path/to/character.jpg \
  --episodes 8 --episode-duration 15

# 2. run the pipeline steps in order
uv run socials audio       --account myacc --season s01  # segments from the song
uv run socials madmom      --account myacc --season s01  # optional beat/drop analysis
uv run socials asr --align --account myacc --season s01  # optional vocal/lyric extraction
uv run socials image       --account myacc --season s01  # character/style bible
uv run socials prompts     --account myacc --season s01 --ref-audio  # video prompts (+ @sound steering)
uv run socials caption     --account myacc --season s01  # social post captions
uv run socials video       --account myacc --season s01 --ref-audio  # generate the episodes

# preview first (only episode e01, 480p) before spending on everything:
uv run socials video --account myacc --season s01 --preview
```

## Commands

| command | what it does |
| --- | --- |
| `init` | create project + season layout, copy song/images |
| `audio` | loudness/spectrogram analysis + LLM-picked episode segments |
| `madmom` | beat/downbeat + drop analysis (deterministic timing telemetry) |
| `asr` | voice separation + transcription (vocals + lyrics) |
| `image` | character "series bible" + style analysis from images |
| `prompts` | per-episode video prompts (sha-verified, `--force` to redo, `--ref-audio` for @sound) |
| `caption` | platform-ready post captions per episode |
| `video` | provider video generation (`--ref-audio`), audio re-mux, AV1 compression, full-season concat |
| `serve` | REST API + web UI |

`socials <command> --help` lists per-command options. Every step is also
runnable standalone as `python -m app.<name>` and is idempotent: completed
work is skipped, failed or stale work is retried.

## Web UI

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

## Configuration

- Project settings live in `project/<account>/config.json` and
  `project/<account>/<season>/config.json` (provider, model, episodes,
  `ref_audio`...). The `--ref-audio` / `--no-ref-audio` flags on `prompts`
  and `video` override the per-season `ref_audio` setting for one run.
- LLM endpoint resolution: project config first, then env overrides:
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`.
- Provider keys via environment (e.g. `PIXVERSE_API_KEY`).
- API auth is off by default; set `SOCIALS_API_KEY` to require a bearer
  token on all endpoints except `/health`.

## Project Layout

```
project/
  <account>/<season>/
    audio/    source song, analysis (incl. madmom.json), episode segments
    prompt/   per-episode prompts + captions
    image/    character/style images
    video/    finished <season>-<episode>.mp4, <season>-full.mp4 + manifest.json
```

The full song is never uploaded to the video provider: the original mp3
segment is re-muxed onto the generated video afterward, and the output is
compressed to AV1 (nvidia nvenc when available, otherwise SVT-AV1). With
`--ref-audio`, the per-episode segment is additionally uploaded once (via
`POST /media/upload`, cached per file) and sent as a pixverse v7 reference
audio - uploads are free, only generated output seconds are billed.

## Audit Trail

Every LLM call is captured next to its workflow outputs as
`llm-request-*.json` / `llm-response-*.json` (raw responses, before parsing;
base64 images replaced by a byte-count note). Video submissions are captured
as `<season>-<episode>.request.json` and referenced from
`video/manifest.json`.

## Development

```bash
uv run ruff check && uv run ruff format --check app tests
uv run pytest -q
uv run ty check && uv run pyrefly check
cd web && npm test && npm run build
```

See `AGENTS.md` for contributor guidance and `docs/` for the specification
(`TASK.md`) and implementation plans (`PLAN-<n>.md`).
