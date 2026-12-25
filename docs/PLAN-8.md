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