# Plan 3 - generate prompts

status: done - implemented in app/prompts.py (--force/--dry-run, sha-verified
prompt files); live-verified on project/testacc/s01. amended 2026-12-25:
sequence count is no longer a fixed 3-5 - the season config carries three
ranges (`text_share_min/max` 0-100 default 40-80, `cuts_min/max` 0-10 default
2-6, `character_min/max` 0-100 default 50-80) and each episode samples one
random value from each; cuts = seams, so a sampled `n` becomes a target of
~`n+1` sequences, and character presence steers the director to feature
@character in the sampled percent of sequences - prompt-side goals the LLM
may deviate from (validation only checks schema/overlap now). amended again
2026-12-25: the workflow is split in two - `app/guides.py` (`socials guides`)
generates the season bible + per-episode guidelines and rolls/bakes the three
tweak values into each guideline JSON's `tweaks` field; `app/prompts.py`
(`socials prompts`) consumes those guides and reads the baked values
verbatim (ranges editable in the web guides section; regenerate-guides
re-rolls; guidelines are hand-editable via the guides REST endpoints before
prompts run). Seasons with pre-split guides keep working: missing `tweaks`
falls back to sampling within the configured ranges. amended 2026-12-28:
prompt-quality follow-ups - (1) deterministic cue cleanup in
`load_season_context` (`clean_cue_text` trims dangling ASR tails and strips
stray punctuation; `dedupe_cues` drops repeated same-time hypotheses) runs
before any LLM call; (3) `validate_prompt_output` post-checks each generated
plan (clip start at 0, gapless cuts, last cut within 0.25s of duration,
decided cue timestamps inside the clip) and logs warnings - warn-only, it
never fails the run. The LLM-instruction rework (idea 2) was skipped by
owner decision.
scope: TASK.md workflow 5 (generate prompts); depends on PLAN-1 + PLAN-2 (done)

decisions carried over from PLAN-1/PLAN-2:

- all code in `app/`; logging via `app/logger.py`; no asserts or prints
- standalone module (`python -m app.prompts`) plus a `socials prompts` subcommand
- LLM via the shared `app/llm.py` chat_json helper (retry x3, fail loudly)
- prompts are reviewable artifacts: this workflow NEVER rewrites an existing
  prompt file without `--force` (PLAN-1 decision)
- idempotent reruns skip episodes whose prompt file already exists

facts verified in repo:

- `app/analyze.py` writes `audio/analysis/insights.json` (validated: genre,
  mood, tempo_bpm, key, energy, sections[{label,start,end}]) and
  `audio/analysis/episodes.json`
  (`{"version":1,"episodes":[{id,start,end,file,timecode}]}`; spans may exceed
  the song duration if the file predates the song - treat start/end as truth)
- `app/analyze_image.py` writes `image/analysis/character.json` (name,
  description, appearance[], palette[], outfit?, camera-language,
  character-description) and `image/analysis/style.json` (optional: style,
  palette[], lighting, mood, rendering); each is paired with a `<name>.sha`
  sidecar holding the sha256 of the images it was built from, which is what
  the staleness check compares (added 2026-12-29: the previous mtime rule
  could not see a removed or edited image)
- `app/asr.py` writes (when run) `audio/asr/<song>-lyrics.json` with a top-level
  `lyrics` string and chunk offsets, plus `-lyrics-aligned.json`; both are
  OPTIONAL inputs for prompts
- season config (`app/config.py` `SeasonConfig`) carries `theme`,
  `episode_count`, `episode_duration`, `song`; prompt output naming is
  `<season>-<episode>.txt` per TASK.md (folder-scoped, no account/song)
- episode count/durations are already fixed in episodes.json; the prompt step
  only splits each episode span internally

## steps

### A. workflow 5 - generate prompts (`app/prompts.py`)

1. load season config, `insights.json`, `episodes.json`, `character.json`,
   optional `style.json`, optional lyrics/aligned lyrics, optional season theme
2. for each episode entry, one LLM call produces a video prompt describing
   3-5 internal sequences: the episode [start, end] is split into
   sub-timecodes by the LLM; prompt text per sequence covers camera, action,
   lighting, sync with music energy; character referenced by the series-bible
   tokens; character need not appear in every sequence
3. lyrics usage is optional: when aligned lyrics exist and the episode span
   overlaps lyric chunks, include a lip-sync/visual-cue hint section; lyrics
   are a hint, never mandatory
4. **character reference name (confirmed 2026-12-19): prompts reference the
   character as `@character`, exactly matching PLAN-4's r2v
   `{type: "subject", ref_name: "character"}`**; the prompt generator emits
   this literal token whenever the character appears, per the client's
   `@ref_name` convention
5. prompt header block (deterministic, not LLM-written): season, episode id,
   episode source mp3 name, [start, end] timecode, target duration, provider +
   model from season config - so a human can review before workflow 7 spends
   credits; the header also gets a trailing `sha256:<self>` self-check line
   (content hash of the prompt body) that PLAN-4 verifies
6. output: `prompt/<season>-<episode>.txt` (e.g. `s01-e01.txt`); existing files
   skipped unless `--force`; a failed LLM episode does not abort the season
   (logged, continues, non-zero exit when any episode failed)
6b. `--dry-run` (suggestion accepted 2026-12-19): log the rendered prompt
   files to stdout without writing anything, so the 3-5 sequence structure can
   be reviewed before workflow 7 spends credits
7. validates the LLM payload: JSON `{sequences: [{timecode, prompt}]}` with
   3-5 sequences, non-overlapping timecodes inside [start, end]; retries via
   chat_json, fails loudly for that episode
8. runs standalone (`python -m app.prompts`) and as `socials prompts`

### B. shared changes

9. register `prompts` in the `app/cli.py` dispatcher + HELP text
10. pytest unit tests under `tests/` for the pure logic: sequence validation
    (count, overlap, bounds), header rendering, lyrics-overlap matching; no
    provider/LLM mocks

### C. docs

11. update `docs/README.md` index with PLAN-3; set this file's status when
    started/done

## verification

- `uv run ruff check && uv run ruff format --check app && uv run pytest -q &&
  uv run ty check && uv run pyrefly check` all pass
- manual: on the existing testacc/s01 project, `socials prompts` produces one
  prompt txt per episode with a valid header and 3-5 in-bounds sequences;
  rerun is a no-op; `--force` regenerates
- prompts reviewed manually for consistency (series bible tokens present,
  style consistent across episodes)

## out of scope (PLAN-4)

- workflow 6: generate caption
- workflow 7: generate video (manifest, --preview, failure isolation)