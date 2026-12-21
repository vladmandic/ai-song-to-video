# Plan 6 - madmom beat/downbeat analysis step

status: done - added `app/madmom.py` (`socials madmom` / `python -m app.madmom`),
the `Echonos-Madmom` submodule at `madmom/` packaged as the `echonos-madmom`
uv workspace member, beat-grid snapping for episode cuts in `app/analyze.py`,
and beat/drop telemetry merged into prompt insights in `app/prompts.py`; all
consumer behavior falls back to the pre-madmom path when the artifact is
missing or stale.

scope: new workflow step between `audio` and `asr`; deterministic signal
analysis only (no LLM, no provider credits).

## what it does

- `socials madmom --account A --season S` runs madmom RNN+DBN beat/downbeat
  tracking, RMS energy, and drop detection on the season song and writes
  `<season>/audio/analysis/madmom.json` (bpm, time signature, beats per bar,
  bar length, beats, downbeats, momentary energy, per-beat energy, drop time +
  strength) with a `song.sha256` staleness sidecar, mirroring the idempotency
  rules of `app/analyze.py`.
- `app/analyze.py` consumes the artifact when its recorded song sha matches
  the current song: beats are merged into the cut-point pool for episode
  boundary snapping, and episode starts are additionally snapped to the madmom
  bar boundaries (downbeats) when the grid looks musically plausible
  (bar length consistent with bpm x beats_per_bar, sane downbeat count). No
  artifact -> scene-cut/onset snapping exactly as before.
- `app/prompts.py` merges a compact `beat_grid` section (bpm, time signature,
  bar length, drop time) into the insights passed to every LLM prompt; without
  the artifact the prompts are unchanged.

## decisions

- **submodule, not a pip dependency**: `madmom` is vendored in
  `Echonos-Madmom` with platform-specific Cython `.so` files; the repo ships
  them prebuilt and `madmom/build_cython.sh` rebuilds them per machine
  (`uv pip install cython numpy setuptools wheel && ./build_cython.sh`).
- **packaging**: the submodule got a minimal `pyproject.toml`
  (`echonos-madmom`) shipping both root modules `src` and `madmom` via
  `module-name = ["src", "madmom"]`. `src` is a namespace package (no
  `__init__.py`) so it merges with the `lyrics` submodule's `src` on
  `sys.path`; both members set `namespace = true`.
- **runtime deps** `mido` + `pyfftw` are declared in the socials
  `pyproject.toml` (librosa/scipy/soundfile already present via the asr stack).
- **snapping tolerance**: reuses `SNAP_TOLERANCE` (+/-30% of the episode
  duration) and the +/-50% duration-guard, so snapped spans stay valid under
  `validate_episodes`.
- **failure isolation**: drop detection failure degrades to `null` fields;
  a corrupt/invalid artifact is ignored with a warning; the workflow itself is
  optional in the pipeline ordering.
- **api + ui integration** (follow-up): `madmom` is a valid REST workflow in
  `app/server.py` (`_invoke` -> `madmom.madmom`, `RunRequest` literal, and a
  `madmom_exists` flag on season status); in the web UI it is an optional
  pipeline step ("include madmom", runs before `audio`) and the audio tab
  shows a beat-analysis summary card from `audio/analysis/madmom.json`.