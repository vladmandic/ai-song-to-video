# MODELS — Model Providers & Models Used by the socials App

Report of every model provider and model the `socials` app itself uses, with
their basic capabilities and the constraints the app works within. This is
app-scoped: which providers/models a season can render with and what they
support. The full provider-adapter catalog (all nine `cli` providers) lives in
the `client` submodule docs.

Validation status: the vidlab table was validated against the live API
(`GET /v1/models/{id}`, 2026-12-29) and is enforced in
`client/cli/vidlab.py` `MODEL_LIMITS` before any submit. The Kie table was
validated against the docs.kie.ai OpenAPI schemas (2026-12-29) and is enforced
in `client/cli/kie.py` `MODEL_LIMITS` before any submit. Pixverse limits were
production-live-verified 2026-11-21/2026-12-21. Tela facts come from
`app/tela.py` (docs/PLAN-10.md).

## How a season picks its model

| Season config field | Default | Meaning |
| --- | --- | --- |
| `provider` | `pixverse` | online media provider passed to `cli.Client` |
| `provider_model` | `v7` | model identifier for that provider |
| `video_backend` | `online` | `online` submits to the provider API via the `client` submodule; `local` runs the `tela` binary on this machine (`app/tela.py`) |
| `mode` | `audio` | `audio` (song-driven) or `story`; for vidlab stories the app additionally requests `generate_audio: true` |

Prompt tokens are provider-agnostic on disk (`@character`/`@sound`/`@vocals`);
for vidlab seasons the wire body rewrites them to `@Image 1`/`@Audio 1`/
`@Audio 2` (character image, song segment, vocals clip). Kie seasons rewrite
them per model the same way (`@Image1`/`@Audio1`, `@image_1`/`@Voice1`, bare
`Image1`/`Audio1`, or prose on magi-2 - see the Kie section).

## Video render backends

| Backend | Config | Output audio | Notes |
| --- | --- | --- | --- |
| PixVerse v7 (default) | `provider: pixverse`, `provider_model: v7` | song segment re-muxed in finalize 7b; `generate_audio: true` for story seasons | reference-to-video fusion; see table below |
| VidLab reference models | `provider: vidlab`, `provider_model: <model>` | same; `generate_audio` only for story (muse models never take the field) | one shared input schema, per-model caps validated client-side |
| Kie reference models | `provider: kie`, `provider_model: <slug>` | same; `generate_audio`-family switch only for story where the model has one (muse/kling-4.0 always generate sound) | per-model presets/fields, caps validated client-side (`client/cli/kie.py`) |
| Tela (local GPU) | `video_backend: local` | generated locally (`--audio generate`) | no song re-mux needed; ignores reference-audio options |

## Pixverse v7 (app default provider)

| Capability | Value |
| --- | --- |
| Workflow | reference-to-video fusion (`image_references` + `audio_references`, refs cited `@name` in prompts) |
| Duration | app clamps to 3–60 s (`app/video.py` DURATION_MIN/MAX; provider allows 3–60) |
| Quality | `480p`/`720p`/`1080p`/`2k` (`--preview` renders e01 at 480p) |
| Image references | character image (subject) |
| Audio references | optional song segment (`@sound`) and vocals (`@vocals`) |
| Audio-reference budget | each clip 3–30 s **and both together ≤ 30 s** (live-verified) — episodes over ~15 s with both clips can be rejected; the app warns but does not truncate |
| `generate_audio` | `false` for audio seasons, `true` for story |

## VidLab models supported by the app

All rows validated against `GET /v1/models/{id}` (2026-12-29). The adapter
raises `CapabilityError` locally on any mismatch; a `generate_audio` field on
the two muse models is dropped with a log line (they always generate sound).

| Model | Resolution | Duration | Reference media | `image_mode` | `generate_audio` | `end_image` |
| --- | --- | --- | --- | --- | --- | --- |
| `magi-2` | 1080p only | 4–30 s | 10 img / 5 vid / 5 aud | no field (always refs) | yes | no |
| `muse-video-2` | 720p only | 4–30 s | 20 img / 5 vid / 5 aud | yes | **no** (always) | no |
| `muse-video-2-enhanced` | 1080p only | 4–30 s | 10 img / 5 vid / 5 aud | yes | **no** (always) | no |
| `pixverse-v7` | 480p/720p/1080p/2k | 3–60 s | 30 img / 5 vid / 5 aud | yes | yes | no |
| `seedance-2.6` | 720p/1080p/4k | 4–30 s | 30 img / 10 vid / 10 aud | yes | yes | yes |
| `seedance-2.6-flash` | 720p/1080p | 4–30 s | 10 img / 5 vid / 5 aud | yes | yes | yes |
| `wan-4-preview` | 480p/720p/1080p | 2–45 s | 50 img / 10 vid / 10 aud | yes | yes | yes |
| `wan-4-prime` | 480p/720p/1080p | 2–45 s | 50 img / 10 vid / 10 aud | yes | yes | yes |
| `kling-4.0` | 720p/1080p | 3–30 s | 10 img / 1 clip (singular `video` field) / **no aud** | yes | no field (native audio always) | no |

`kling-4.0` ([Kling 4.0 model docs](https://docs.vidlab.ai/models/kling-4.0),
`GET /v1/models/kling-4.0`, validated 2026-12-29: reference images constrained
to 0.4–2.5 aspect ratio) has no audio-reference fields — on this model the app
skips the `@sound`/`@vocals` reference clips (the client would drop them
anyway, with a log line) and the song keeps its 7b re-mux as the soundtrack.

Aspect ratios (`aspect_ratio`): `16:9 9:16 1:1 4:3 3:4 21:9`, plus `adaptive`
except magi-2 and both muse models; `muse-video-2-enhanced` takes no 21:9;
vidlab `pixverse-v7` additionally `3:2 2:3`; `kling-4.0` only `16:9 9:16 1:1`.

App constraints still apply on top: episode durations are clamped by the app
(3–60 s), and the audio-reference budget only binds on pixverse (vidlab models
take up to 5 aud refs each).

## Kie models supported by the app

All rows validated against the docs.kie.ai OpenAPI schemas (2026-12-29). The
adapter raises `CapabilityError` locally on any mismatch; audio-switch fields
a model lacks are dropped with a log line. Set `provider: "kie"` and
`provider_model` to one of these slugs:

| Model slug | Preset | Duration | Reference media (img / vid / aud) | Audio switch |
| --- | --- | --- | --- | --- |
| `magi-2/reference-to-video` | 1080p only | 4–30 s | 10 / 5 / 5 (`reference_audio_urls`) | `generate_audio` |
| `muse/video-2-0` | 720p only | 4–30 s or auto (`-1`) | 20 / 5 / 5 (`reference_audios`, aspect field is `ratio`) | **no field** (sound always) |
| `pixverse-v7/reference-to-video` | `quality` 480p/720p/1080p/2k | 3–60 s | 30 (`image_references`) / 5 / 5 (`audio_references`) | `generate_audio_switch` |
| `kling-4.0/reference-to-video` | 720p/1080p/4k | 3–30 s | 10 (`image_urls`) / 5 / **3** (`voices`) | **no field** (native audio) |
| `happywan/video` | 480P/720P/1080P | 2–45 s or auto (`-1`) | 50 / 10 / 10 (`reference_audio_urls`) | `audio` |
| `happywan/video-prime` | 480P/720P/1080P/4K | 2–45 s or auto (`-1`) | 50 / 10 / 10 (`reference_audio_urls`) | `audio` |

Notes:

- Kie has **no seedance family and no muse-2-enhanced**; the app's
  `wan-4-preview`/`wan-4-prime` map to `happywan/video`/`happywan/video-prime`
  here (same 50/10/10 caps, 2–45 s, 4K on prime).
- Reference citations differ per model: the app rewrites the prompt tokens to
  match what it sends - pixverse-v7 and muse name references `@Image1`/
  `@Audio1`/`@Audio2`, kling-4.0 uses `@image_1` plus `@Voice1`/`@Voice2`
  voice names, happywan uses bare `Image1`/`Audio1`, magi-2 expects prose
  ("the first reference image"). Audio slots are numbered over the clips
  actually sent, so a vocals-only run cites its first slot.
- HappyWan clips are 2–45 s each with a 45 s total reference-clip budget
  (stricter than the app's generic audio budget, which only warns).
- Aspect ratios: magi-2 takes no `auto`; muse spells it `ratio: auto`;
  happywan spells the auto value `adaptive` (the client maps it); prime adds
  `UHD`/`DCI` at 4K. Kling-4.0 takes `auto`.

## Tela local backend (`video_backend: "local"`)

- Renders on this machine, serially, one episode at a time (single GPU), in
  `serve` sub-mode (default: one `tela serve` daemon per run, episodes
  submitted as `/v1/videos` HTTP jobs) or `render` sub-mode (a `tela render`
  process per episode); the sub-mode is the `tela_mode` season-config field.
- Frame count is computed from episode duration: `17*n + 5` frames at 24 fps.
- Generates its own audio (`--audio generate`); the reference-audio options
  (`@sound`/`@vocals`) are ignored with a warning.
- Fixed pipeline (not UI-configurable): int8 quantization of dit/text/attn,
  `er_sde` sampler, `h264_nvenc` crf 15 yuv420p, spark off, spectral off,
  cuda-graph off, encode-cache on.
- UI/config knobs: model folder (`tela_models_dir`), checkpoint + lora
  (dropdowns listing that folder's `diffusion_models/` and `loras/`
  safetensors), size,
  steps, spark and upscaler toggles, free-form extra args.
- Requires the `tela` binary on PATH (warned otherwise); the provider/model
  identity is `tela` + the configured checkpoint everywhere the renderer is
  named — the manifest entry and the prompt-file header both report the
  effective renderer, never the season's (inert) online `provider`.

## LLM (guides, prompts, caption, image analysis)

- OpenAI-compatible chat API; base URL defaults to `http://localhost:8080`.
- Resolution order: project `config.json` `llm` block, then env overrides
  `SOCIALS_LLM_BASE_URL`, `SOCIALS_LLM_API_KEY`, `SOCIALS_LLM_MODEL`.
- Model identifier is free-form (default `local-model`); any OpenAI-compatible
  model works. Used by the guides, prompts, caption, and image-analysis
  workflows — never by the video step.

## Other bundled models (not app-configurable)

| Stage | Model / tool | Purpose |
| --- | --- | --- |
| Lyrics | demucs | voice/vocals separation (`lyrics/` submodule) |
| Lyrics/ASR | qwen3-asr (+ optional gemini polish) | lyrics + timestamps (`lyrics[asr]`, project venv) |
| Audio analysis | vendored `madmom` (Echonos-Madmom) | beats/downbeats, RMS energy, drop detection (`<season>/audio/analysis/madmom.json`) |
| Enhancement | `dlss/` submodule (NeuralRender denoise/sharpen, FrameGen, SuperRes) | optional post-provider render enhancement (models auto-download from HuggingFace) |