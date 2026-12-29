# PLAN-12: kie provider reference-to-video support (client + app)

status: done

Adds/validates the Kie reference-to-video models the socials app can render
with - the same model set the vidlab provider supports, mapped onto Kie's
market slugs. Delivered:

Client (`client/` submodule):

- `cli/kie.py`: `ModelCaps` + `MODEL_LIMITS` for the six validated
  reference-to-video models (`magi-2/reference-to-video`,
  `muse/video-2-0`, `pixverse-v7/reference-to-video`,
  `kling-4.0/reference-to-video`, `happywan/video`, `happywan/video-prime`;
  docs.kie.ai OpenAPI schemas, 2026-12-29). `_apply_model_limits` validates
  reference counts, resolution (canonical per-model case is rewritten;
  mismatch raises `CapabilityError`), aspect value, duration bounds (incl.
  `-1` auto where allowed), and the audio-switch field (dropped with a log
  line when the model has none - muse/kling-4.0 always generate sound).
- `cli/kie.py`: new `audios` kwarg (paths or URLs) - uploaded through the
  file-stream upload and placed per model (`reference_audio_urls` /
  `reference_audios` / `audio_references` / `voices`); named-reference models
  get positional `Audio1`/`Voice1`... names a prompt can cite.
- `cli/kie.py`: per-model image placement for `kling-4.0` (`image_urls`) and
  `pixverse-v7` (`image_references` with `ref_name`); `_normalize_aspect_field`
  reworked (`kling-4.0` keeps `aspect_ratio`, muse renames `aspect_ratio` to
  `ratio`, `auto` maps to `adaptive` for happywan/wan30 regardless of source
  field).
- Model mapping decisions (owner-confirmed): Kie has no seedance family and
  no muse-2-enhanced - skipped; `wan-4-preview`/`wan-4-prime` map to
  `happywan/video`/`happywan/video-prime`.
- `test/test_kie_caps.py`: 15 no-network payload/validation tests.
- `docs/kie.md`: validated-models table + `--ref-audio` manual-test note.

App:

- `app/video.py`: `provider: "kie"` support end-to-end - `request_kwargs`
  drives preset/aspect/audio-switch field names from `cli.kie.MODEL_LIMITS`
  (unknown models send shared params only); `build_audio_references` returns
  local paths for kie (the adapter uploads them); `_kie_prompt` rewrites
  `@character`/`@sound`/`@vocals` per model (`KIE_TOKEN_STYLES`), numbering
  audio slots positionally over the clips actually sent; submit and
  wire-capture branches record the local-path references and rewritten
  prompt.
- `tests/test_video.py`: 13 new tests (request kwargs per model, prompt
  rewriting incl. vocals-only slot numbering, submit shape, capture shape).

Docs: `MODELS.md` Kie section + validation-status note, root `README.md`
provider list, `AGENTS.md` provider paragraph, `client/cli/README.md` KIE
row, `client/docs/kie.md`.

No live paid probes were needed: every schema fact came from the
docs.kie.ai OpenAPI pages (fetched as `.md`) and the free
`GET /api/v1/models` inventory.