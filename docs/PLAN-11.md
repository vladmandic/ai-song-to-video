# PLAN-11: vidlab reference-media support (client + app)

status: done

Makes the `vidlab` provider work with reference media the way pixverse v7
already does, for the models this app renders with. Delivered:

Client (`client/` submodule):

- `cli/vidlab.py`: reference-media reference inputs on every video model -
  `videos`/`audios` kwargs, `end_image`, the `video` submit argument mapped
  to a reference clip, explicit `image_mode` validation (`first_frame`
  cannot mix with extra media; `magi-2` refuses the field).
  `MODEL_LIMITS` records the per-model reference caps (magi-2,
  muse-video-2(-enhanced), pixverse-v7, seedance-2.6(-flash),
  wan-4-preview/prime) and is validated client-side before submitting;
  unknown models keep the legacy pass-through behaviour. All local files
  (images, clips, sounds, end frames) upload through `POST /v1/uploads`;
  URLs and data URIs pass through.
- `docs/vidlab.md`: model table + reference-media section + caps table;
  `kling-4.5-preview` deliberately left out until its Omni Reference ships.
- `test/test_vidlab_video` CLI: `--ref-video`, `--ref-audio`, `--end-image`
  flags; the fixed 20-reference cap moved to the adapter's per-model table.
- Unit tests: `test/test_vidlab_refs.py` (13, no network).

App:

- `app/video.py`: provider-aware submit for `provider: "vidlab"` seasons -
  `image` list + `audios` paths instead of pixverse `image_references` /
  `audio_references`; `quality` renamed to vidlab `resolution`; prompt
  tokens rewritten on the wire only (`@character` -> `@Image 1`,
  `@sound` -> `@Audio 1`, `@vocals` -> `@Audio 2`, prompt files keep their
  sha-tracked tokens); `build_audio_references(provider=...)` returns local
  paths for vidlab (the adapter uploads them); the data-URI fallback hands
  the local path to the adapter; wire-request capture records the vidlab
  request shape.
- Tests: `tests/test_video.py` vidlab submit/capture/kwargs cases.

Docs: README.md video section lists the online providers and the token
mapping; `client/cli/README.md` + `client/test/README.md` provider tables
updated; AGENTS.md provider note.

Follow-up (2026-12-29, after a live 400 on test-account/test-season):
`muse-video-2` refuses the `generate_audio` field entirely ("It takes:
resolution, prompt, images, image_mode, video, videos, audio, audios,
duration, aspect_ratio, extra"). Per the owner's request, every input
param is now validated against the models - tables cross-checked against
the authoritative `GET /v1/models/{id}`:

- `cli/vidlab.py`: `MODEL_LIMITS` extended to full per-model params
  (resolutions, aspect-ratio sets, duration bounds, `generate_audio`,
  `end_image`); `_validate_params` refuses mismatches locally with
  CapabilityError before the call (one deliberate exception: a
  `generate_audio` kwarg on a field-less model is dropped with a log
  line - both muse models always generate sound anyway, so dropping it
  preserves the outcome and keeps story seasons usable on them).
- `app/video.py`: `request_kwargs` no longer sends `generate_audio` at
  all for vidlab audio seasons (the song segment is re-muxed in 7b);
  story seasons still ask for `generate_audio: true`.
- Tests: client `test_vidlab_refs.py` 20 (7 new param-validation cases);
  app `tests/test_video.py` 64 (2 new request_kwargs cases).

Follow-up (2026-12-29, kling-4.0 end-to-end): `kling-4.0` is now validated
(`GET /v1/models/kling-4.0` + docs.vidlab.ai/models/kling-4.0) and in
`MODEL_LIMITS`: 720p/1080p, 3-30 s, ratios 16:9/9:16/1:1, 10 image refs, a
SINGULAR `video` reference clip (the adapter sends `video`, not `videos`,
when a known model caps at one clip), no `audios` (refs dropped with a log
line; the app skips them up front via `vidlab_takes_audios` so the wire
capture stays truthful), no `generate_audio` (dropped like the muse models).
Tests: client `test_vidlab_refs.py` 24; app `tests/test_video.py` +4 cases.