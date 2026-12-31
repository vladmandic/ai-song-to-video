# Plan 7 - dlss render-enhancement step

status: done - added `app/dlss.py` (`socials dlss` / `python -m app.dlss`,
server `_invoke` dispatch), the `dlss` uv workspace member with the merged
`src` namespace fix, the season config `dlss_*` fields, the shared `device`
settings rename, and the web `dlss` tab + pipeline step. Verified: 284
backend tests, lint/type/pylint green, web lint/test/build green, and live
CUDA runs of the dlss pipeline (sample 480p→960p SuperRes; real episode via
`socials dlss`).

Decisions confirmed by the owner (2026-12-25):

- a separate `dlss` workflow between `video` and `finalize` that enhances the
  raw provider renders in place (`video/raw/`), keeping the provider original
  as `<name>.provider.mp4`; `finalize` stays untouched;
- UI exposes the main dlss knobs (ops, VSR scale, FG factor) as a
  per-season `dlss` config block edited from a new `dlss` tab; the compute
  device is shared with the existing settings device field, which is renamed
  from `asr_device` to a plain `device`;
- the default enabled operation chain is the full `nsf`;
- `dlss` becomes a uv workspace member; `dlss/src/__init__.py` is removed and
  `dlss/dlss.py` switches to submodule imports so the merged `src` namespace
  keeps working for `madmom` + `lyrics`.

scope: new workflow step between `video` and `finalize`; local GPU/CPU model
inference only (no LLM, no provider credits - models download free from
HuggingFace `SD-Next/DLSS` on first use).

## what it does

- `socials dlss --account A --season S [--episodes e01,e02] [--force]` runs
  the dlss pipeline (NeuralRender denoise/sharpen, FrameGen interpolation,
  SuperRes upscaling - selected by the season config `dlss_ops` string) on
  each finalized-pending episode's raw render:
  - the provider original in `video/raw/<season>-<ep>.mp4` is preserved as
    `video/raw/<season>-<ep>.provider.mp4` on the first run; later runs always
    enhance from that backup, so changing the options re-processes the
    provider render instead of double-enhancing;
  - the enhanced render replaces `video/raw/<season>-<ep>.mp4`; `finalize`
    then muxes + compresses it exactly as before (dlss output has no audio
    track, which is why the step must run before the 7b re-mux);
  - a `<season>-<ep>.dlss.json` sidecar records the options + provider-render
    sha256, so episodes whose render/options did not change are skipped
    (idempotent re-runs, same convention as the other staleness sidecars);
  - `--force` redoes every selected episode regardless of the sidecar.
- device: the project settings `device` field (renamed from `asr_device`,
  `SOCIALS_DEVICE` env override, legacy `asr_device` key still read); empty =
  auto (cuda when available, else cpu). The dlss workflow and the asr
  workflow share this one setting.

## packaging

- `dlss/` (this repo's submodule) becomes a uv workspace member like
  `madmom`: socials `pyproject.toml` gains `dlss` in `[tool.uv.workspace]`
  members, `[tool.uv.sources]`, and project dependencies.
- `dlss/src/__init__.py` is removed and `dlss/dlss.py` imports the pipeline
  classes from `src.<module>` directly; `src` stays a merged namespace across
  `madmom/src`, `lyrics/src`, and `dlss/src` (never add `__init__.py` back).
  The spec JSONs are loaded with `Path(__file__).with_name(...)` already, so
  namespace packaging changes nothing there.
- `dlss` joins ruff `extend-exclude` and pylint `ignore-paths` (it manages
  its own linting, line-length 180).

## api / server

- `dlss` joins `RUN_WORKFLOWS` + the `RunRequest.workflow` literal; the
  server `_invoke` dispatches it with the `episodes` filter + `force`.
- `SeasonConfigRequest` + season config gain `dlss_ops` (subset of `nfs`),
  `dlss_vsr_scale` (1.0-4.0), `dlss_fg_factor` (1-8), plus optional
  `dlss_nr_intensity` / `dlss_nr_colour` / `dlss_nr_local_tone` /
  `dlss_nr_skin_structure` (0.0-4.0, null = the dlss module profile default
  and the CLI flag is not passed); validated in
  `config._validate_season_fields` like every other season field. A cleared
  NR knob (null) is an explicit reset: `put_season_config` writes it through
  instead of filtering it out like the episode-plan keys. There is no
  per-season crf or fg mode: the dlss output encoder + rate come from the
  project codec settings via `ffmpeg.dlss_encode()` (the software encoder of
  the configured codec family at the quality-slider rate, since nvenc ignores
  the generic `crf` stream option), and the dlss fg-mode default is kept.
- `SettingsRequest.asr_device` -> `device`; the settings GET/PUT keys follow
  (the legacy `asr_device` key is migrated on save).
- `EpisodeStatus.dlss_exists` marks episodes whose `.dlss.json` sidecar
  matches the current options + provider render (drives the UI pipeline dot).
- `DELETE .../videos/{name}` also removes `<name>.provider.mp4` +
  `<name>.dlss.json` so a deleted episode re-renders from scratch.

## web ui

- new `dlss` segment tab between `videos` and `runs`: options card with a
  fixed 3-slot stage strip (each slot selects off / n / f / s; slots define
  the execution order, picking an op scheduled elsewhere dedupes the later
  duplicate) plus a chain read-out; below it, a section per scheduled op -
  "neural render" (intensity / colour / local tone / skin structure inputs,
  empty = profile default), "superres" (scale), "frame gen" (factor) - a
  save button, a read-only device/encoder line sourced from settings, and a
  run button that starts a season-scoped `dlss` run through the live-run
  machinery.
- `PIPELINE_STEPS` gains `dlss` between `video` and `finalize` (icon,
  include-title, GPU stages, `stepDone` from `dlss_exists`); the workspace
  run-chain hint text follows.
- settings compute card: the device field is relabeled `device`.

## tests

- `tests/test_dlss.py`: option validation ranges, sidecar staleness
  (options change / provider sha change / force), provider-backup creation,
  skip paths, `_invoke` dispatch with a fake dlss module.
- existing tests touching `asr_device` updated to `device` + a legacy-key
  compat test.
## follow-up (2026-12-29)

- av1 discrepancy fix: the dlss intermediate render and the watermark burn
  hardcoded 8-bit `yuv420p`, downgrading every av1/hevc-family render (the
  project's quality ladder is defined for 10-bit). The dlss CLI gained
  `--pix-fmt` (auto: 10-bit for the av1/hevc encoders) + `--preset` (matches
  the 7c compress preset); `app/dlss.py` passes both from the project codec
  settings (new `ffmpeg.pix_fmt_for` / `ffmpeg.dlss_preset` helpers);
  `app/watermark.py` burns with `pix_fmt_for(encoder)`. Both knobs are part
  of the sidecar options record, so existing seasons re-enhance once after
  this change.

- hw intermediate fix (2026-12-31): `ffmpeg.dlss_encode()` used to always
  pick the family's SOFTWARE encoder because the generic `crf` stream option
  does nothing on nvenc. The dlss pipeline now maps `--crf` to `cq` with
  `rc=vbr`/`-b:v 0` when the codec ends in `_nvenc` (verified through PyAV),
  so `dlss_encode()`/`dlss_preset()` follow the hw setting like the 7c
  compress (nvenc encoders at preset p7, software encoders unchanged). The
  sidecar options record carries the encoder, so existing seasons re-enhance
  once; the watermark burn inherits the same encoder via `dlss_encode()`.
