# Plan 4 - generate caption and video

status: done - implemented in app/caption.py + app/video.py (7b mux of original
audio segment, 7c AV1 compress via nvenc/svtav1, manifest resume); live-verified
(captions; video e2e in progress on testacc/s01).
scope: TASK.md workflow 6 (generate caption) and 7 (generate video); depends on
PLAN-1 + PLAN-2 (done) and PLAN-3 (prompts)

decisions carried over from PLAN-1/PLAN-2:

- all code in `app/`; logging via `app/logger.py`; no asserts or prints
- every step is a standalone module plus a thin `socials <step>` subcommand
- provider API keys are env-only (PLAN-1): the season config stores the
  provider name; the client adapters read `PIXVERSE_API_KEY` etc. from env
- failure isolation: per-episode status in the manifest; reruns only retry
  failed units (PLAN-1 decision)
- cost tracking: per-season `video/manifest.json` (job id, model, credits,
  timestamp, status per clip)
- **provider route (confirmed by owner 2026-12-19): native `pixverse` provider,
  model `v7`, NO fallback route.** If v7/fusion fails live, the error surfaces
  in the manifest and a human decides; the workflow tries nothing else
- V7 duration is 1-60 s (platform capability map,
  docs.platform.pixverse.ai/model-capability-map); the earlier "3-60 s (fal V7
  schema)" note conflated it with C1 (1-15 s). The duration clamp upper bound
  is 60; the 3 s lower bound is our own floor
- preview resolution is **480p** (V7 supports `480p`; the native adapter
  passes `quality` as-is - the first preview run verifies native acceptance)
- **generated audio stays OFF in the video request** (confirmed 2026-12-19):
  V7 audio (BGM/SFX/dialogue) would clash with the song; the client's kwargs
  pass `generate_audio: false` through to the API, no CLI knob
- **manifest entries carry `prompt_sha256`** (confirmed 2026-12-19): the
  sha256 of the episode prompt body is compared against the live prompt on
  every run; a mismatch after a PLAN-3 `--force` marks the entry stale and
  regenerates even when status is `completed`, instead of trusting the cached
  video. The prompt file's self-check line is verified on load; a corrupt or
  missing self-check line fails the run for that episode with a clear error

facts verified in repo (client submodule):

- `cli.Client(provider=..., api_key=..., config=...)` facade; PROVIDERS include
  `pixverse`, `kie`, `fal`, `luma`, etc. `Client.submit(model=..., prompt=...,
  workflow="reference-to-video", image_references=[...], duration=N,
  quality="720p", aspect_ratio="9:16")` returns a `Response` with
  `status` ("completed"/"failed"), `request_id`, `media_urls`, and
  `.bytes[0]` (fetched mp4 bytes); `Response.error_summary()` for logs
- PixVerse r2v request shape (per client/test/test-pixverse-video.py):
  `image_references: [{type: "subject", ref_name, image_url}]` (max 10),
  prompt mentions the ref as `@ref_name`; `quality` (not "resolution") carries
  the preset; duration 1-15 s
- **V7 nuance** (client/test/samples.sh): "KIE's pixverse-v7 fusion endpoint
  needs ..." - `dump.sh` v7 generation runs through the native `cli` package;
  r2v/i2v are unit-tested only, not live-tested (client/docs/pixverse.md
  "Known gaps") -> the `--preview` gate below is the first live r2v validation
- PixVerse sync polling: `submit()` blocks up to `ClientConfig.poll_timeout`
  (default 600 s); most failures come back as HTTP 200 + non-zero ErrCode and
  surface as exceptions with mapped statuses (401/402/429/422/502)
- `Response.bytes` may be EMPTY when the fetch fails (it swallows errors):
  the caller must treat an empty bytes list as failure, not success
- PixVerse `image_url` references must be fetchable URLs (jpeg/png/webp,
  <20 MB, <=10000 px); `client/cli/core.py` `prepare_media()` can inline local
  files as `data:` URIs but pixverse `_build` does NOT call it for refs: a
  local path goes through `_image_id` -> `upload_image_file()` -> `img_id`;
  passing `image_url` = a data URI only works if the native API accepts data
  URIs there (unverified), otherwise the adapter's upload path is the fallback
- **character reference handling (confirmed by owner 2026-12-19): prefer
  base64 data URI in the request; if the native API rejects it on the first
  preview run, fall back to the adapter's `upload_image_file()` -> `img_id`.
  The app implements both: try `image_url` = data URI first, on provider error
  retry that episode once with `img_id` uploaded (logged, no CLI knob)**
- `generate_audio` kwarg name is unconfirmed for native v7 (fal calls it
  `generate_audio_switch`): first preview run reveals the correct shape, then
  the request builder is adjusted once so it works out-of-the-box

## steps

### A. workflow 6 - generate caption (`app/caption.py`)

1. input: the season's prompt files (`prompt/<season>-<episode>.txt`), the
   series bible (`image/analysis/character.json`), season theme, song name
2. one LLM call per episode: short platform-ready post text (e.g. instagram:
   caption + a few hashtags), matching the episode's visual narrative; saves
   `prompt/<season>-<episode>.caption.txt` next to the prompt
3. idempotent: skips existing caption files unless `--force`; a failed episode
   does not abort the season (non-zero exit when any failed)
4. runs standalone (`python -m app.caption`) and as `socials caption`

### B. workflow 7 - generate video (`app/video.py`)

5. reads season config (provider, provider_model, resolution, aspect_ratio)
   and the prompt files; requires at least one prompt to exist (suggests
   running PLAN-3 otherwise)
6. for each episode: `cli.Client(cfg.provider)` + `submit` with
   `workflow="reference-to-video"`, the episode prompt, and the season's
   `image/char-*` file as a `{type: "subject", ref_name: "character"}`
   reference; the prompt already contains `@character` mentions and the short
   `character-description` from character.json (PLAN-3 injects both) so no
   extra text is added here; pass `generate_audio: false` (no CLI knob)
7. **reference image strategy (owner decision 2026-12-19): first attempt sends
   the local char image as a base64 data URI in `image_url`; if the provider
   rejects it, retry that episode once via the adapter's `upload_image_file()`
   -> `{type, ref_name, img_id}`; the successful strategy is logged so the
   first preview run settles it. The `generate_audio` kwarg shape is likewise
   adjusted once after the first preview run so it works out-of-the-box**
8. duration: `min(15, max(3, round(episode_duration)))` seconds (episode is
   one single model call; V7 minimum is 3 s)
9. raw provider output saved to `video/raw/<season>-<episode>-<account>-<song>.mp4`
   from `response.bytes[0]`; empty bytes -> failed entry, never an empty file
10. `video/manifest.json` (versioned like configs): per episode
    `{id, provider, model, status: pending|completed|failed, prompt_file,
    prompt_sha256, music_segment, request_id, credits, url, file,
    started_at, finished_at, error, preview, wire_request}`; written after
    EVERY episode so a crash mid-run leaves a consistent manifest; reruns skip
    completed entries whose `prompt_sha256` still matches and retry failed or
    stale ones. `wire_request` names `<video>/<season>-<episode>.request.json`
    (added 2026-12-19): the exact provider submit payload - prompt body,
    image references, model, duration/quality/aspect_ratio/generate_audio -
    with base64 data URIs replaced by a `<N bytes - b64 omitted>` note
11. credits: recorded from the response payload when present (pixverse webhook
    shape carries `credits`; poll results may not) - otherwise null, plus an
    estimated-credits log line from client/PRICING.md rates; cost column is
    best-effort
12. `--preview`: generate ONLY e01 at `480p` regardless of season resolution
    (validation gate; does not touch manifest entries of other episodes and
    marks its manifest entry `preview: true`); `--episodes e01,e03` filters an
    explicit subset; `--force` redoes completed entries
13. failure isolation: provider exceptions (incl. HttpProviderError 401/402/
    429) per episode -> manifest entry `failed` with `error_summary()`, loop
    continues; overall exit code non-zero when any episode failed; refuse to
    run when the prompt folder holds more prompts than `episode_count` (guards
    against a partially deleted season)

### C. post-processing per episode (owner decision 2026-12-19)

14. **7b reattach music:** the provider returns silent video; after download,
    mux the episode's original audio segment (`audio/` extracted mp3, matched
    by episode timecodes) as the audio track: `ffmpeg -i generated.mp4 -i
    segment.mp3 -map 0:v -map 1:a -c:v copy -c:a aac -shortest final.mp4`.
    The raw provider file is kept as `video/raw/<...>.mp4`, the muxed result
    becomes `<season>-<episode>-<account>-<song>.mp4`. One season = one song
    (confirmed); the song is never uploaded to the provider
15. **7c compress:** re-encode the muxed file with hardware AV1 -
    `ffmpeg -y -i muxed.mp4 -c:v av1_nvenc -preset p7 -tune hq -multipass
    fullres -rc vbr -cq 35 -b:v 0 -pix_fmt p010le -spatial-aq 1 -temporal-aq 1
    -aq-strength 10 -rc-lookahead 32 -c:a copy` (constants from TASK.md 7c);
    if nvenc is unavailable (`h264_nvenc`-style probe or encoder probe
    failure), fall back to `-c:v libsvtav1` (or skip with a logged warning -
    `--no-compress` CLI knob); compression is a manifest step state, so a
    compress-only failure marks the entry `completed` in the video phase but
    surfaces `compress: failed` + retry via the same `socials video` rerun
    (never re-spends provider credits)
16. manifest entries additionally record `prompt_file` (path) and
    `music_segment` source file for traceability of stale detection

### D. shared changes

17. register `caption` + `video` in the `app/cli.py` dispatcher + HELP text
18. `app/ffmpeg.py` gains `mux_audio(video, audio, out)` and
    `compress_av1(in, out)` helpers (probe nvenc availability once, cached);
    pytest tests cover the command builders without invoking ffmpeg
19. pytest unit tests under `tests/`: manifest load/save + status transitions
    (skip-matching, retry-failed, stale-on-sha-mismatch, compress retry),
    episode filter parsing, duration clamp (`min/max` rule above); no provider
    network mocks

### E. docs

20. update `docs/README.md` index with PLAN-4; set this file's status when
    started/done; sync `docs/TASK.md` notes if implementation deviates

## open questions

- none - resolved 2026-12-19: provider=pixverse, model=v7, no fallback;
  audio never uploaded to provider (music reattached in 7b); one season = one
  song
- residual risk (not a question): native pixverse `quality` presets are
  documented for C1 (`360p/540p/720p/1080p`); whether the native v7 endpoint
  accepts `480p` is unverified and is exactly what the `--preview` gate
  checks first. If it rejects `480p`, preview falls back to the lowest
  preset the API accepts - a config fix, not a route change.

## verification

- `uv run ruff check && uv run ruff format --check app && uv run pytest -q &&
  uv run ty check && uv run pyrefly check` all pass
- manual: `socials caption` on testacc/s01 writes caption files;
  `socials video --preview` produces one 480p mp4 with the song segment
  muxed back in and AV1-compressed, and a manifest with a completed e01
  preview entry; `socials video` full run fills the remaining episodes at
  season resolution; kill+rerun resumes from the manifest; corrupted manifest
  entry is retried, not duplicated; a compress-only failure is retried
  without re-spending credits

## out of scope (later plans)

- workflow beyond caption+video: multi-platform variants, upload automation
  (PLAN-5 when needed)