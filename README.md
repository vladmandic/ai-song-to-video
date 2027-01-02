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
- Sets the per-episode tweak ranges (lyrics frequency, narrative frequency,
  camera cuts, character presence) that the `guides` workflow samples and
  bakes into each episode
- Story seasons (`--mode story`, see below) skip the song/video inputs and
  write a deterministic episode timeline from `--total-duration` instead

### Story mode

- Alternative to the audio-driven pipeline: a season with no input song,
  driven entirely by text and visuals
- The mode is stored on the season config and locked at creation - switching
  modes later means creating a new season (`--mode story --total-duration N`)
- The episode count is derived as `ceil(total_duration / episode_duration)`,
  capped at 99; the timeline is written deterministically to
  `audio/analysis/episodes.json` and `init` (`socials init`, the workspace
  re-tile pill, or the server endpoint) stays deterministic and re-runnable:
  it only refreshes the folder tree and the episode timeline
- A character image is still required; the style image stays optional in
  story mode (style analysis is skipped without it, like every mode)
- Season config additions: `story_tone` (any mode) shapes the guides and
  prompts; story-only `sound_direction` guides provider-generated sound and
  `arc_style` (`episodic` | `serialized`) tells the LLM whether every episode
  is self-contained or one arc resumes across episodes
- The `video` step requests provider-generated audio (`generate_audio`) with
  the sound direction attached; `finalize` skips the re-mux step and keeps
  the provider audio (compression and full-season concat unchanged)
- Captions and the rest of the pipeline work exactly as for audio seasons;
  the web UI shows the derived timeline in a story-only init tab and replaces
  the audio/asr steps with `init`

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
  `guides`/`prompts` merge bpm/bar-length/drop telemetry into the LLM
  insights. Without the artifact both steps behave exactly as before

### ASR

- Separates the vocal stem (Demucs)
- Transcribes the lyrics (Qwen3-ASR), with an optional forced-alignment
  pass (`--align`) producing word-level timestamps (Qwen3-ForcedAligner)
- Runs eager: nothing in this workflow is `torch.compile`d (it happens once
  per season, so the cold compile buys nothing). The CUDA toolkit's `ptxas`
  is resolved and exported into the process environment before any GPU work,
  because cuDNN/triton JIT needs it and a missing one surfaces as a bare
  "Cannot find ptxas" mid-inference
- When the LLM endpoint is local, its weights are released
  (`POST /unload`) before the GPU work starts, so demucs/qwen and the LLM
  server do not contend for VRAM; a fully cached pass skips the unload

### Image

- Analyzes character and style images to create a "series bible" for the
  season
- Runs a safety check over every season image (`image/analysis/safety.json`):
  a 0-100 score plus a `safe`/`suggestive`/`nsfw` rating and a short reason,
  scored for an SFW public social delivery; shown in the image tab's details
  card
- Every analysis writes a `<name>.sha` sidecar (`character.sha`, `style.sha`,
  `safety.sha`) recording the sha256 of the images it was built from, so
  replacing, editing or removing an image invalidates it; `--force`
  re-analyzes

### Guides

- Generates the season series bible and per-episode guidelines (story arc,
  synopsis/visual-direction/motifs, per-episode summary + beats)
- Samples each episode's tweak values once (lyrics on-screen-text share,
  narrative-caption share, camera cuts, character presence within the
  season's config ranges) and bakes them into the episode guideline;
  `--force` re-rolls and regenerates
- The guidelines are reviewable and editable before prompts run (web UI or
  direct JSON edits)

### Prompts

- Consumes the guides (season bible + per-episode guidelines) plus hints,
  audio, lyrics, and image analysis to generate the final prompts
- Generates per-episode video prompts with clip-relative timecodes; lyric
  cues serve as imagery clues, lip-sync moments (`@character`), and diegetic
  on-screen text, within the baked per-episode values. On-screen text runs
  on two independent channels with separate budgets: lyrics text (decided
  lyric-cue assignments, capped by the lyrics-frequency knob) and narrative
  captions (story narration quoted in sequence prompts, capped by the
  narrative-frequency knob); both are validated against their budgets
- Lyric cues are de-fragmented before any LLM sees them: dangling trailing
  ASR words ("… that's") are trimmed and repeated same-time hypotheses are
  deduplicated
- Every generated plan gets a warn-only post-check in the run log: clip
  start/gaps, last-cut vs duration mismatch, and decided cue timestamps
  landing outside the clip
- Optional `@sound` token guidance so prompts steer the model with the episode's
  original song segment

### Caption

- Generates platform-ready social post captions for each episode
  (optional verbatim hashtags via `--tags`)

### Video

- Generates the episodes with the media provider (parallelized); provider
  concurrency-limit errors are retried with backoff instead of failing the
  episode
- Online providers: `pixverse` (v7 fusion) by default, `vidlab`
  reference models (`magi-2`, `seedance-2.6`/`seedance-2.6-flash`,
  `wan-4-preview`/`wan-4-prime`, `muse-video-2`/`muse-video-2-enhanced`,
  `pixverse-v7`, `kling-4.0` — no audio references on that one), and `kie`
  reference models (`magi-2/reference-to-video`, `muse/video-2-0`,
  `pixverse-v7/reference-to-video`, `kling-4.0/reference-to-video`,
  `happywan/video`/`video-prime`); set `provider`/`provider_model` on the
  season config. The character image, song segment and vocals clip ride as
  reference media on all of them (the wire prompt cites them per provider —
  vidlab positionally as `@Image 1`/`@Audio 1`/`@Audio 2`, kie per model as
  `@Image1`/`@Audio1`, `@image_1`/`@Voice1`, bare names or prose; the prompt
  files keep the `@character`/`@sound`/`@vocals` tokens); per-model
  capabilities are tabulated in [MODELS.md](MODELS.md)
- Per-season render backend switch (web UI provider card and the new-project
  form): `online` (default) submits to the provider API through the `client`
  submodule; `local` renders on this machine (`app/tela.py`), one episode at
  a time on the single GPU, in one of two sub-modes:
  - `serve` (default): boots a single `tela serve` daemon for the run and
    submits every episode to it over its OpenAI-compatible HTTP API
    (`POST /v1/videos`, polled to completion, the mp4 downloaded, the job
    deleted); the daemon shuts down after the last episode
  - `render`: runs a separate `tela render` process for each episode
- The new-project form's online mode picks provider/model/resolution/aspect
  either from dropdowns limited to the validated models (default) or from
  free-form fields ("manual")
- Local mode exposes the tela model folder (`--models`) plus checkpoint
  (`--checkpoint`) and lora (`--lora`) dropdowns listing the safetensors
  found in that folder's `diffusion_models/` and `loras/` subfolders (the
  stored value always stays selectable; a lora's `:strength:mode` suffix is
  preserved when picking a file), render size (`--size`) as width/height
  sliders (384-1536 px, step 32) with the computed aspect ratio shown
  beside them, steps (`--steps`), the spark and upscaler toggles, and a
  free-form extra-args field appended
  verbatim; the frame count is calculated from the episode duration
  (17*n + 5 frames at 24 fps) and every assembled command (or serve job
  payload) is captured in the episode's wire-request sidecar
- Local mode ignores the reference-audio options (tela generates its own
  audio) and warns when the `tela` binary is not on PATH
- Serve-mode jobs report their live progress percentage (the `progress`
  field of `GET /v1/videos/{id}`) into the run's progress record, so the
  web UI's task progress bar advances smoothly while an episode renders -
  tela is the only provider that exposes progress inside a job rather
  than per job; every provider's per-episode step count still advances
  the integer bar
- When both the LLM endpoint and the render backend are local, the LLM is
  asked to unload its weights (`POST /unload` on the server root) right
  before a local render so the two do not contend for VRAM; a failed
  unload only logs and the render proceeds
- Optionally sends each episode's song segment as a
  reference audio (`@sound`)
- Tracks progress in the video manifest; the raw renders stay in
  `video/raw/` until the finalize step delivers them
- The videos tab lists and plays the raw renders as soon as they land
  (badge `raw`), without waiting for dlss/finalize to deliver the finals

### DLSS

- Optional local enhancement of the raw provider renders via the
  `dlss/` submodule (NeuralRender denoise/sharpen, FrameGen frame
  interpolation, SuperRes neural upscaling; GPU or CPU, no provider credits)
- When the LLM endpoint is local, its weights are released (`POST /unload`)
  before the enhancement loop, so the pipeline and the LLM server do not
  contend for VRAM; a run with nothing to enhance skips the unload
- The operation chain (stage ordering), the NeuralRender knobs and the
  SuperRes / FrameGen knobs are per-season settings edited in the web UI
  dlss tab; the output encoder and rate follow the project codec settings,
  and the compute device is the shared project setting
- The intermediate render carries the codec family's pixel depth
  (10-bit for the av1/hevc families) and the same encoder + preset the hw
  preference and the 7c compress use; the watermark burn keeps the depth
  too, so no stage silently downgrades the render
- The provider original is preserved as `<episode>.provider.mp4` and every
  run enhances from it, so changing the options re-processes the provider
  render instead of double-enhancing; a sha-indexed sidecar skips episodes
  that are already enhanced (`--force` to redo)
- Runs before finalize, because the enhanced renders carry no audio track

### Watermark

- Optional mark burned into the raw provider renders, run as the FIRST step
  of the finalize workflow (before the re-mux), configured per-season in the
  web UI watermark tab (enable toggle, image upload, position, scale,
  opacity, padding)
- Single ffmpeg pass overlays the image (scale = fraction of the render
  width; opacity 0..1; padding = edge-inset fraction for the anchored
  position; one of eight anchored positions or a seeded-random placement)
  with no audio; the encoder and rate follow the project codec settings
- The provider original is preserved as `<episode>.provider.mp4` (shared with
  the dlss backup) and every run re-burns from it, so changing the options
  re-processes the original instead of double-marking; a
  `<episode>.watermark.json` sidecar records the options + provider/output
  sha256 and skips episodes already carrying exactly this mark (`--force` to
  redo). Re-finalizing after a burn re-muxes/re-compresses the changed raw.
- Runs standalone too: `uv run socials watermark --account <acc> --season <season>`

### Finalize

- Re-muxes the original audio segment onto each generated video (story
  seasons have no original song: the re-mux step is skipped and the
  provider-generated audio is preserved)
- Compresses the result with the configured codec (AV1 by default: nvenc
  when available, else SVT-AV1) at the configured quality, and tracks
  progress in the video manifest; failed/unfinalized episodes retry without
  re-spending provider credits (`--force` to redo)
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
uv run socials guides      --account myacc --season s01  # season bible + episode guidelines
uv run socials prompts     --account myacc --season s01 --ref-audio  # video prompts (+ @sound steering)
uv run socials caption     --account myacc --season s01  # social post captions
uv run socials video       --account myacc --season s01 --ref-audio  # generate the episodes
uv run socials finalize    --account myacc --season s01  # re-mux, compress, concat

# preview first (only episode e01, 480p) before spending on everything:
uv run socials video --account myacc --season s01 --preview
uv run socials finalize --account myacc --season s01 --episodes e01
```

## Commands

| command | what it does |
| --- | --- |
| `init` | create project + season layout, copy song/images |
| `audio` | loudness/spectrogram analysis + LLM-picked episode segments |
| `madmom` | beat/downbeat + drop analysis (deterministic timing telemetry) |
| `asr` | voice separation + transcription (vocals + lyrics) |
| `image` | character "series bible" + style analysis from images |
| `guides` | season bible + per-episode guidelines with baked tweak values (`--force` to re-roll + regenerate) |
| `prompts` | per-episode video prompts from the guides (sha-verified, `--force` to redo, `--ref-audio` for @sound) |
| `caption` | platform-ready post captions per episode |
| `video` | video generation, online provider or local `tela` backend (`--ref-audio`); raw renders in `video/raw/` |
| `dlss` | local GPU enhancement of the raw renders (see dlss step) |
| `watermark` | burn the season watermark into the raw renders (normally run inside finalize) |
| `finalize` | audio re-mux, compression, full-season concat (`--no-compress` to re-mux only) |
| `serve` | REST API + web UI |

`socials <command> --help` lists per-command options. Every step is also
runnable standalone as `python -m app.<name>` and is idempotent: completed
work is skipped, failed or stale work is retried.

## Web UI

Build the client once, then everything is served by a single process:

```bash
cd web && pnpm install && pnpm run build && cd ..
uv run socials serve          # open http://127.0.0.1:8000
```

Accounts (project directories) whose name starts with `_` are hidden from the
UI. The topbar's hidden-projects filter button (next to the theme button)
toggles them on or off at any time; its initial state follows the server's
`uv run socials serve --all` startup flag, and an explicit toggle is
remembered across reloads.

All workspace runs go through a global work queue shared across every
project, so run staging lives with the season while run execution lives in a
global console:

- The "execute" card on the workspace tab is where you select what should run:
  pick the workflows (in pipeline order, with the current options) for the open
  season, then "queue" stages them into the global queue. It does not start
  anything.
- The run console is pinned to the bottom of the viewport on every route
  (projects, season tabs, settings). Collapsed it is a status bar: an activity
  light, what is running (`workflow · account / season` with its live
  percentage), and the expand toggle. Expanded it carries "run" (executes the
  queued items serially - one at a time, in order; a failed item stops the
  queue, fix it and press run again to resume), "clear" (empties the queue),
  "stop" (halts the active run), the queue table (each item's project, status,
  note, plus per-item run/remove actions) and, behind the "log" checkbox, the
  server log tail ("follow" keeps it pinned to the newest line). Its expanded /
  collapsed state is remembered across reloads.
- The topbar carries the run status pill beside the LLM health pill
  (`idle`, `N queued`, `workflow · account / season` while busy, `… failed`);
  clicking it opens the console.

Items added while the queue is draining join that run. The queue keeps
draining after you close the page - but it lives in server memory only and
does not survive a server restart. A workflow that generated nothing (every
artifact was already in place) still succeeds and the queue item carries a
"reused" note in its dedicated column - the status stays binary, the note
tells the story.

The console carries two progress bars: an overall one across the chained
workflows of the run, and an individual one for the running task (e.g.
`video 2/9`; tela serve renders additionally advance it smoothly with the
job's live intra-job percentage).

For development, run `pnpm run dev` in `web/` alongside `socials serve`
(the dev server proxies `/api` to port 8000).

The UI shows every artifact's state per season, triggers each workflow with
options (force, preview, episode filter), edits the season series bible and
the per-episode guidelines (and the tweak ranges they bake in) on the
"guides" tab, inspects prompts/captions per episode — including the exact
JSON request sent to the video provider — and plays finished videos.

The new-project form and the dlss/watermark tabs share one set of project
defaults: the form's provider and tweaks sections and both tabs carry
"set default" (persist the section's values into `project/defaults.json`)
and "reset" (restore the stored values). The new-project form prefills from
these defaults, and a season config that does not set a defaults-managed key
inherits it. The dlss and watermark tabs autosave every edit half a second
after the last change - there is no save step.

## Configuration

- Project settings live in `project/config.json` (llm endpoint/model +
  stored api-key fallback, asr device, ffmpeg path, 7c codec family +
  hardware acceleration + quality) and
  `project/<account>/config.json` +
  `project/<account>/<season>/config.json` (provider, model, episodes,
  `ref_audio`...). The `--ref-audio` / `--no-ref-audio` flags on `prompts`
  and `video` override the per-season `ref_audio` setting for one run.
- `project/defaults.json` stores the defaults-managed season-config keys
  (provider/tela, tweak ranges, dlss, watermark placement - the watermark
  image stays per-season). It is written by the UI's "set default" actions
  and fills any defaults-managed key a season config does not set; the
  hardcoded values in `app/config.py` remain the last-resort fallback.
- LLM endpoint resolution: project config first, then env overrides:
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY` (wins over the stored
  fallback), `SOCIALS_LLM_MODEL`.
- "test connection" in the settings UI (`POST /api/v1/settings/test`) tests
  the endpoint/model currently in the form, not the stored config; a drafted
  value wins over the env override for that one check.
- Provider keys via environment (e.g. `PIXVERSE_API_KEY`).
- API auth is off by default; set `SOCIALS_API_KEY` to require a bearer
  token on all endpoints except `/health`.

## Project Layout

```
project/
  <account>/<season>/
    audio/    source song, analysis (incl. madmom.json), episode segments
    prompt/   season bible + per-episode guidelines, prompts + captions
    image/    character/style images
    video/    finished <season>-<episode>.mp4, <season>-full.mp4 + manifest.json
```

The full song is never uploaded to the video provider: the original mp3
segment is re-muxed onto the generated video afterward, and the output is
compressed with the configured codec (AV1 by default - nvidia nvenc when
available, otherwise SVT-AV1; x265 and x264 also available, hardware
acceleration optional) at the configured quality. With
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
cd web && pnpm test && pnpm run build
```

See `AGENTS.md` for contributor guidance and `docs/` for the specification
(`TASK.md`) and implementation plans (`PLAN-<n>.md`).
