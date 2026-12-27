# PLAN-9: story mode

status: done

Alternative season mode with no input audio: the narrative is driven entirely
by text and visuals. Audio-driven seasons keep their current behavior
unchanged; the mode is chosen at creation and locked for the season's life.
Delivered: config fields + validation, deterministic story init (timeline
math), init-as-workflow server endpoint, story-aware prompts/video/finalize,
web create-form mode switch + story fields, story workspace pipeline (init
pill/tabs, init timeline card), tests and README section.

## decisions (confirmed in chat, 2026-12-27)

- mode stored per season; locked at creation (switching = new season)
- episode count derived as `ceil(total_duration / episode_duration)`, capped
  at 99 (init/form validate); every episode renders at the full
  episode_duration
- story episodes get provider-generated audio (`generate_audio: true`);
  finalize 7b re-mux is skipped for story seasons, the provider audio is
  preserved; 7c compress / 7d concat unchanged
- character image remains required in story mode; the story-mode season
  section additionally carries the style image
- `init` runs immediately at creation (server-side, as today) so the story
  workspace lands with the init pill completed; the init workflow still
  exists as a re-runnable pill (forced re-tile after duration changes)
- captions unchanged (prompts-only source already works)
- new season-config options: `story_tone` (BOTH modes), `sound_direction` +
  `arc_style` (story mode); on-screen-text policy dropped
- `init` stays deterministic (folder tree + episode math + config); all LLM
  creative work stays in guides/prompts; the guides step seeds each episode
  with an arc-style beat scaffold

## scope

### backend

- `app/config.py`:
  - `SeasonConfig.mode: str = "audio"` (validated: `audio` | `story`)
  - `SeasonConfig.story_total_duration: float = 0.0` (story only, > 0 when
    mode=story; `(0, 99 * episode_duration]` after the ceil cap)
  - `SeasonConfig.story_tone: str = ""` (free text, both modes)
  - `SeasonConfig.sound_direction: str = ""` (story only)
  - `SeasonConfig.arc_style: str = "episodic"` (story only; `episodic` |
    `serialized`)
  - `_validate_season_fields` gains membership/range checks; story seasons
    without a song must not trip existing song-required guards
- `app/init.py` (`--mode story --total-duration N`):
  - story path: no audio required or touched (no loudness, stems, segments);
    places the character image + style image; computes
    `episode_count = ceil(total/episode_duration)`; writes a deterministic
    `audio/analysis/episodes.json` (e01..eNN, spans `[i*dur, (i+1)*dur)`,
    no segment files) with the same entry shape `validate_episodes` and all
    downstream readers expect; idempotent, `--force` re-tiles
  - downstream modules keep reading `audio/analysis/episodes.json` unchanged
    for both modes (naming oddity accepted: it is the season analysis dir)
- `app/api_models.py`: `InitRequest` gains `mode`, `total_duration`,
  `story_tone`, `sound_direction`, `arc_style`; `RunRequest` workflow
  Literal gains `"init"`; `SeasonStatus` gains `mode` + story fields
- `app/server.py`: `"init"` added to `RUN_WORKFLOWS` + `_invoke` (runs the
  init workflow story-aware, force = re-tile); `get_season_config`
  projection extended with the new keys (known gotcha: explicit projection);
  seasons list endpoint returns `[{id, mode}]` objects instead of bare ids
- `app/video.py`: `generate_audio` is `True` for story seasons (`False`
  stays for audio mode); `sound_direction` appended to the video request
  prompt text when set; wire-request capture unchanged
- `app/guides.py`: story branch — no audio/song insights or madmom
  attachments; season bible from character + `story_tone` + prompt hints;
  per-episode guideline = deterministic beat scaffold (setup / escalation /
  turn, adjusted by `arc_style`: episodic = self-contained per episode,
  serialized = prior-episode hook resumed + new hook) filled by the existing
  LLM guideline call; prior-summary chain unchanged
- `app/prompts.py`: story branch — no lyric cues, no text-share sampling,
  no audio telemetry; prompts built from episode guideline beats +
  character continuity + prior arc; cuts/character-presence tweaks kept
- `app/finalize.py`: entry mux step skipped when the episode has no audio
  segment (story): plan goes straight to compress (or copy when already
  final); concatenation unchanged
- `app/rename.py` / season copy: tolerate empty `song_file` (story seasons)

### web

- `web/src/views/projects.tsx`:
  - hero split into two panes with a separator (CSS grid + divider): left =
    current song-to-videos copy + `.hero-eq`; right = story-mode intro with
    its own ornament glyph (visually balanced, no equalizer)
  - create form "basics": mode switch (segmented buttons "audio driven" /
    "story mode"); only basics expanded initially
  - story mode swaps the season section: season id, total duration, episode
    duration + read-only derived "→ N episodes" hint, style image (required
    upload/path). audio mode form unchanged
  - story section: adds `story_tone` (both modes), `sound_direction` +
    `arc_style` (story only)
  - tweaks: text-frequency row hidden in story mode; cuts + character
    presence stay
  - submit sends the new fields; story creation lands in the workspace with
    init already done
- `web/src/views/season.tsx`:
  - tab list and pipeline pills branch on `status.mode`: story hides
    madmom/audio/asr pills + audio/asr tabs, adds a leading `init` pill
    (`init → image → guides → prompts → videos → dlss → watermark →
    finalize`); stepper row chunking becomes dynamic (no hardcoded 5/5)
  - story run options: `ref-audio`, `asr-align`, `use-lyrics`,
    `ref-vocals` not rendered; force/preview/compress stay
  - `stepDone("init")` = episode count matches
    `ceil(story_total_duration / episode_duration)`; `InitTab` (story only)
    renders the derived episode timeline as a read-only summary card
- `web/src/api.ts` + store: seasons list type now carries `mode`
- home grid: season chips get a mode icon (`Ico.music` / `Ico.book`) +
  distinct chip background for story
- `web/src/style.css`: hero split, story chip tint, segment control styles

### docs

- README.md: story-mode section (creation flow, init, pipeline differences,
  provider-audio note) in the same change
- TASK.md: story-mode scope line

### tests

- backend: story init episodes.json shape + ceil math + 99 cap, mode/field
  validation, finalize mux-skip for segment-less entries, server init
  workflow + SeasonStatus.mode, seasons list shape, copy with empty song
- web: `stepDone("init")` + per-mode pipeline helpers in the season.helpers
  vitest suite

## phases

1. backend: config + init story path + api_models + server (status endpoint,
   init workflow, seasons list shape) + tests
2. backend: guides/prompts story branches + video generate_audio +
   finalize mux-skip + tests
3. web: create-form mode switch + hero split + chip indicators
4. web: story workspace tabs/pills/run-options + init timeline card
5. docs + full check suite (six backend checks + web lint/test/build)

## notes / risks

- provider billing may differ with `generate_audio: true` (pixverse charges
  more with audio); no probe call planned — flag wired, effect documented
- `episodes.json` entries for story seasons carry spans but no segment file;
  `video.find_segment` returning None must degrade gracefully everywhere it
  is consulted (7b is the only real consumer)
- `InitRequest.episodes` stays untouched: story episode count is derived,
  the form field is display-only
- existing seasons parse as `mode: "audio"` — zero migration