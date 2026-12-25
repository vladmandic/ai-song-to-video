# PLAN-8: watermark burn-in step

status: done

Burn an image mark into the raw provider renders as the first step of the
finalize workflow, configured per-season.

## scope

- config: per-season `watermark_enabled` / `watermark_image` /
  `watermark_position` / `watermark_scale` / `watermark_opacity` /
  `watermark_padding` fields with validation (position membership, scale
  0.02..1, opacity 0..1, padding 0..0.2; the scale is the width fraction
  itself — the burn multiplies `iw*scale`, no /100)
- app/watermark.py: sidecar-based burn-in (provider backup, freshness skip,
  forced re-burn from the provider original so options never double-burn),
  one ffmpeg overlay pass; also runnable standalone as `socials watermark`
- app/finalize.py: 7a watermark pass before the mux/compress plan; a
  re-finalize after a burn re-muxes/re-compresses the changed raw
- server: season-config projection, `watermark` upload field (fixed
  `image/watermark.<ext>` name), api-model request fields
- web: watermark tab (enable toggle, image upload + preview, position select,
  scale/opacity/padding sliders, save); `Ico.water` icon

## notes

- mirrors the dlss backup/sidecar pattern; `PROVIDER_SUFFIX` is shared with
  dlss, so a dlss backup is reused as the burn source
- the "random" position is seeded from the file name (stable across runs) so
  the sidecar freshness check stays correct

## deviations (backend audit, 2026-12-25)

- the burn source is no longer always the provider original: when a fresh
  dlss record certifies the raw render as its enhanced output, THAT enhanced
  render is the source (burning the provider original would silently discard
  the enhancement). The exact source bytes are preserved as
  `<name>.premark.mp4` (PREMARK_SUFFIX); option-change re-burns read it back
  so they never double-burn. A provider re-render that replaced the raw under
  a stale watermark sidecar becomes the new backup + burn source. `delete`
  video also removes the watermark sidecar + premark backup.
## deviations (backend audit round 4, 2026-12-25)

full end-to-end re-audit of every backend workflow; fixes:

media/render chain:
- app/watermark.py: the burn filtergraph now uses `scale2ref` (the only
  filter in this ffmpeg build accepting `main_w` in the width expression)
  plus a `colorchannelmixer=aa=` alpha step - previously the "random"
  position crashed (EINVAL on `main_w` in a plain `scale`) and the opacity
  setting was silently ignored
- app/finalize.py 7a: per-episode `OSError` guard (one bad episode no
  longer aborts the season) and the compress re-arm now fires only on an
  actual sidecar mismatch - unchanged runs no longer rewrite every final
  video on every finalize
- app/watermark.py: when the `.provider.mp4` backup is missing but the raw
  already carries the mark and the `.premark.mp4` survives, the premark is
  restored as the backup instead of baking the current mark into the
  "original"
- app/dlss.py: the watermark sidecar is consulted before treating a changed
  raw as a provider re-render - a watermarked raw no longer overwrites the
  untouched backup (which would enhance the marked bytes and double-mark
  after the finalize re-burn)

server/config:
- app/runs.py: an aborted "lost" run is terminal for late updates - the
  unwinding worker's outcome no longer overwrites it
- app/server.py put_settings: partial PUT semantics (`exclude_unset`) so
  omitted fields keep their stored values; the config is saved BEFORE the
  tool path/codecs are applied (a failed save no longer diverges memory
  from disk); the SOCIALS_FFMPEG_PATH env override still wins at apply time
- app/server.py put season config: `exclude_unset` - a partial PUT no longer
  resets omitted fields to their pydantic defaults
- app/server.py get_character: pools `char-*` candidates across ALL seasons
  and serves the newest one account-wide (was: newest within the first
  season only)
- app/server.py get_settings: a corrupt stored codec quality degrades to the
  default instead of 500ing
- app/api_models.py: `episode_duration` bounds now (0, 600] like the config
  validation (the UI could not PUT 61-600s); every `SettingsRequest` field
  is optional (partial-PUT support)

analysis:
- app/madmom.py `load_fresh_artifact` + app/prompts.py: the madmom
  telemetry merges into prompt insights only when its recorded song sha
  matches the current song (a song swap no longer merges stale bpm/drop
  data); app/madmom.py validation: the beats grid requires all-numeric
  elements like the downbeats already did (mixed grids crashed `float()`
  downstream)
- app/prompts.py `prompt_is_stale`: reuse skips verify the existing prompt
  file's header source/span against the episode entry - a re-analyze that
  moves cuts now regenerates instead of staying coherently stale
- app/caption.py: the caption + sha sidecar writes moved inside the
  per-episode failure envelope
- app/asr.py `load_insight_genre`: corrupt/non-object insights.json falls
  back to "auto" instead of crashing the workflow

known-low, deliberately unchanged:
- delete_video leaves aborted `.dlss-tmp.mp4`/`.watermark-tmp.mp4`/
  `.compressed.mp4`/`.remux.mp4` files; an emptied sidecar with a surviving
  provider backup can re-burn the old backup over a new raw (rare);
  `is_final()` matches codec family only; output-side `-ss` in the segment
  extractors is deliberate (frame-accurate, slower)
- server: uploads write directly (no tmp+rename), copy_season has gaps for
  empty dirs, put_prompt/put_caption are not atomic, malformed progress
  dicts prune lazily, multi-process uvicorn would split the in-memory run
  registry
- analysis: analyze's skip-existing is existence-only but the episode
  plan itself regenerates on song-sha change; asr fresh-lyrics skip does
  not re-verify stems; guides CLI partially-set range overrides are
  discarded; analyze_image progress stops at 1/2; probe_duration accepts
  NaN
