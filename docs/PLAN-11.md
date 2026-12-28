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