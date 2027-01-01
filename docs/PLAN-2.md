# Plan 2 - audio asr and image analysis

status: done (2026-12-19: lyrics pyproject added as workspace member, app/asr.py
and app/analyze_image.py implemented; all checks + tests pass; verified e2e -
vocals wav + qwen3-asr lyrics json + aligned json on samples, character.json
and style.json from samples images; reruns are no-ops)
scope: TASK.md workflows 3 (run audio asr) and 4 (analyze image); depends on PLAN-1

implementation deviations from plan:

- the asr extra also needs `torchcodec` (torchaudio save backend)
- demucs/qwen/align are called with path strings (`str(path)`, not `Path`)
- torch import sites carry dual `ty`/`pyrefly` ignore markers so the package
  type-checks without the asr extra installed

decisions carried over from PLAN-1:

- all code in `app/`; logging via `app/logger.py`; no asserts or prints
- submodules imported as packages, not subprocesses
- every step is a standalone module (`python -m app.<name>`) plus a
  `socials <step>` subcommand
- LLM via the `openai` package against the configured endpoint; `--force` to redo
- idempotent reruns reuse existing artifacts when newer than their inputs

facts verified in repo:

- lyrics submodule: no `pyproject.toml`; code is `src/{split,lyrics,align}.py`
  with heavy deps (`requirements.txt`: torch, demucs, qwen_asr, transformers,
  soundfile, google-genai...); CLI entrypoints are `cli/{split,lyrics,align}.py`
- demucs CLI flags (`cli/split.py`): `--save --format mp3 --compile`, writes
  `<input>-<stem>.<format>` next to the input
- lyrics CLI (`cli/lyrics.py`): `LyricsExtract(model, aligner)` called with
  `genre`, `language`, `context`, chunking params; output dict has `chunks` (text
  + `offset_seconds`), `timestamps`, `metadata`
- align CLI (`cli/align.py`): `LyricsAlign` force-aligns a lyrics file to a
  vocals stem; needs torch device/dtype args
- image analysis (workflow 4) needs a vision-capable chat model through the same
  openai-compatible endpoint (base64 data URI image input)
- `LyricsExtract.DEFAULT_GENRE = "auto"` with a `genres.json` of presets, so
  passing the insights.json genre is an enhancement, not a requirement
- Demucs defaults to `torch.device('cuda')`; qwen ASR loads
  `Qwen/Qwen3-ASR-1.7B` from HuggingFace on first use (~GB download)
- demucs model options: `htdemucs_ft` (4-stem, slow/best), `htdemucs`,
  `hdemucs_mmi`; `cli/split.py` runs the model twice (warmup cost) - the app
  calls the library once

additional decisions:

- device handling: `app/asr.py` auto-detects `cuda` and falls back to `cpu`
  when unavailable (`--device` override); log the chosen device
- `--compile` is opt-in only (torch.compile hurts short runs; long sessions
  benefit); demucs stems are cached so repeats skip separation entirely
- first-run model download is logged as INFO with an estimate warning;
  download failures surface as errors with the HF repo id
- the app uses the lyrics library classes (Demucs, LyricsExtract, LyricsAlign)
  directly, not the `cli/` wrappers, and logs through `app/logger.py`
- vocals are wav, never mp3, and always downsampled to 16 kHz mono: lossless
  for ASR but small (~2 MB/min); keep the 16 kHz default rather than adding a
  `--sr` knob unless a future model needs more

## steps

### A. lyrics submodule packaging

1. add a minimal `pyproject.toml` to `lyrics/` (decided: minimal submodule
   edits are OK) as a uv workspace member; keep the existing `src/` package
   layout so `from src.split import Demucs` keeps working without touching
   `cli/` logic
2. `lyrics` heavy deps (torch, demucs, qwen_asr, transformers, google-genai)
   go in `[project.optional-dependencies] asr` so a plain `uv sync` does not
   pull torch into every environment; install with
   `uv sync --extra asr` when running the asr workflow
   > superseded: `lyrics[asr]` is now a required dependency (owner decision
   > 2026-12-19, see PLAN-UI.md); torch is imported lazily inside asr function
   > bodies, so other workflows and the server never load it
3. verify `import` of demucs/lyrics/align classes from the app venv only after
   installing the asr extra
4. add pytest unit tests under `tests/` for whatever pure logic `app/asr.py`
   and `app/analyze_image.py` introduce (path/artifact naming, JSON parsing,
   idempotency checks); no mocks for provider calls

### B. workflow 3 - audio asr (`app/asr.py`)

4. reads season config + `audio/analysis/insights.json` (genre best-guess from
   PLAN-1) plus the source song audio
5. demucs separation: vocals stem written to `audio/asr/<song>-vocals.wav`
   downsampling to 16 kHz mono (`Demucs(target_sr=16000, _mono=True)` +
   `save(fn, wav, 16000, mode='wav')`); 16 kHz is native ASR territory, the
   default 44.1 kHz is wasted bytes for lossless vocals
   (idempotent: skip when file exists unless `--force`)
6. qwen3-asr transcription with the genre from insights.json:
   `audio/asr/<song>-lyrics.json` (chunks with offset_seconds), `--genre`
   override flag available
7. optional alignment step (`--align`) producing
   `audio/asr/<song>-lyrics-aligned.json` via LyricsAlign when the user wants
   word/line timestamps beyond chunk offsets
8. outputs land in `audio/asr/` so `insights.json`/`episodes.json` stay clean
9. runs standalone (`python -m app.asr`) and as `socials asr`

### C. workflow 4 - analyze image (`app/analyze_image.py`)

10. feeds `image/char-*.jpg` (required) and `image/style-*.jpg` (optional) to
    the vision LLM; saves `image/analysis/character.json` and
    `image/analysis/style.json`
11. character.json is a "series bible": canonical description, appearance
    tokens, palette, outfit, camera/style language - the exact context injected
    into every later prompt generation; short-form `character-description`
    string kept separate because it is the one passed to PixVerse with the
    reference image
12. style analysis reuses the same llm helper as analyze (extract shared
    `app/llm.py` chat helper in this plan)
    - request/response audit trail (added 2026-12-19): when a capture
      directory is passed (analyze -> `audio/analysis`, analyze-image ->
      `image/analysis`, prompts/caption -> `prompt/`), every LLM call writes
      `llm-request-<stamp>-<n>.json` (payload before sending, base64 images
      stubbed as `<N bytes - b64 omitted>`) and `llm-response-<stamp>-<n>.json`
      (raw text before fence/JSON parsing) into that directory; best effort,
      never fails the workflow
13. runs standalone (`python -m app.analyze_image`) and as `socials analyze-image`

### D. docs

14. update `docs/TASK.md` workflow 3/4 notes if implementation deviates;
    update this file's status when started/done

## verification

- `uv run ruff check && uv run ruff format --check app && uv run ty check && uv run pyrefly check`
- manual on samples: demucs + asr on a `samples/song-*.mp3` produces vocals +
  lyrics json; image analysis on `samples/char-cartoon.jpg` produces
  character.json + style.json; reruns are no-ops without `--force`
- lyrics deps import inside `.venv` without polluting unrelated installs

## out of scope (later plans)

- workflow 5: generate prompts (PLAN-3) - consumes lyrics-aligned output,
  series bible, episodes.json, previous-episode context
- workflow 6: generate video (PLAN-4)
- workflow 7: generate caption (PLAN-4 or PLAN-5)
## follow-up (2027-01-01): asr runs eager + resolves its own cuda toolkit

- `Cannot find ptxas` (raised by cuDNN's JIT engine path, not by anything in
  this repo) killed a server asr run 20s into transcription. Two changes in
  `app/asr.py` + the new `app/cuda.py`:
  - `cuda_tools.prepare("asr")` resolves `ptxas` (PATH, then CUDA_HOME /
    CUDA_PATH, then `/usr/local/cuda*`) and exports the toolkit's `bin`
    ahead of PATH + `CUDA_HOME`/`CUDA_PATH` BEFORE torch is touched, so every
    JIT lookup sees a working toolchain; when none exists it says so in the
    run log instead of failing with the tool's own message.
  - `cuda_tools.force_eager()` switches dynamo off for the process
    (`TORCHDYNAMO_DISABLE=1` + `torch._dynamo.config.disable`): asr runs once
    per season, and the demucs `--compile` flag is gone - `separate_stems`
    never compiles now.
