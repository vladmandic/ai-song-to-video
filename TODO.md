# TODO — toward amazing music videos

Ranked roughly by impact-to-cost. Numbered items can be referenced anywhere
(e.g. "see TODO #3"). Top-level goal: episodes that feel like a *show*, cut
to the music, and perform on social feeds — including the majority of
viewers who watch muted.

---

## 1. Multi-shot episodes cut to the music

**Problem:** one episode currently maps to one prompt → one generated clip
stretched over one audio segment. Real music videos are edited: fast cuts on
the beat, held frames on breakdowns. This is the single biggest quality
ceiling in the pipeline.

**Proposal:**

- 1.1 The prompts workflow gains a **shot list** step: instead of one prompt
  per episode, the LLM drafts 2–5 shots with per-shot visuals, camera
  movement, and intent (build / drop / sustain / breath).
- 1.2 Shot boundaries snap to the existing madmom telemetry (beats,
  downbeats, energy/drop detection) via the `_beat_snap` / `snap_to_beats`
  machinery in `app/analyze.py`. Shot durations quantized to beats or bars
  (e.g. shots on downbeats during drops, half-bar during verses; one long
  held shot with slow camera move during breakdowns).
- 1.3 Each shot is generated as its own provider job (short duration, same
  character/style refs). **Chaining:** shot k+1 uses shot k's final frame as
  a reference image (pixverse r2v image refs) for in-shot continuity; store
  extracted final frames under `<season>/video/frames/`.
- 1.4 Local ffmpeg concat of the episode's shots (stream-copy or re-encode
  at 7b time) before the audio re-mux. `maybe_concat_full` stays as the
  season-level concat and is untouched.
- 1.5 Manifest gains a `shots` array per episode (files, prompts, refs,
  durations); resume/skip logic tracks per-shot completion so a failed shot
  re-pays only for that shot, not the episode.
- 1.6 UI: VideosTab episode inspector shows the shot list with per-shot
  thumbnails and rerun buttons.

**Cost note:** ~3x provider credits per episode — pair with #3 (draft mode)
and #7 (generation cache) to control spend.

**Deliberate non-goal:** no timeline editor in the web UI; the pipeline
stays script-driven and ffmpeg does the cutting.

---

## 2. Burned-in synced lyrics / captions overlay

**Problem:** most social viewers watch muted; nothing currently appears on
screen telling them what the song says. Word-level ASR timestamps already
exist.

**Proposal:**

- 2.1 Render ASS subtitles from `<season>/audio/asr/<song>-lyrics-aligned.json`
  in the final mux step (7b) via ffmpeg `subtitles=` filter with a styled
  `[V Styles]` section (font, outline, accent color matching the brand).
- 2.2 Support two overlay modes, selectable per season config:
  - `karaoke` — word-level progressive highlight using per-word start/end;
  - `classic` — line-level captions with plain fade-in/out.
- 2.3 Auto-generate per-episode social captions (hook line + hashtags) with
  the LLM, writing them next to the episode (e.g.
  `video/<season>-<episode>.social.json`); fill the existing `tags` field on
  run requests with generated hashtags instead of leaving it empty.
- 2.4 Safe-zone awareness: keep overlays inside the middle band of the 9:16
  frame (avoid platform UI covering top/bottom edges) — configure via
  ASS margins.

---

## 3. Draft → judge → final loop

**Problem:** iterating on prompts requires full-cost generations, and bad
clips ship unless a human notices.

**Proposal:**

- 3.1 **Draft mode** per run request: `draft: true` generates at low
  resolution and/or shorter duration (where the provider supports it), at a
  fraction of the cost. Draft outputs live under `video/drafts/` and never
  feed `maybe_concat_full`.
- 3.2 **Vision-LLM judge**: given the final frames (or an ffmpeg scene-sample
  strip) + the shot/episode prompt, score on prompt fidelity, artifacts, and
  character likeness (0–10 + short reason). Scores land in the manifest and
  the episode inspector. Judge runs on ffmpeg-extracted frames — no new
  provider integrations.
- 3.3 **Auto-redo policy**: episodes scoring below a threshold (config, default
  off-by-default so costs stay predictable) are resubmitted with an
  appended negative-feedback hint, up to N retries per run.
- 3.4 Per-episode accept/reject workflow in the UI: reject marks the entry
  for regeneration with an editable hint; accept clears the flag.

---

## 4. Character & style consistency (make it feel like a show)

**Problem:** every episode references whatever character/style images the
season config holds at the time; there is no canon, so the "show" drifts.

**Proposal:**

- 4.1 **Character sheet**: a one-time workflow (`socials characters` or part
  of init) that generates/collects a canonical turnaround set per named
  character (front/side/expression variants) into `<season>/image/characters/`
  and locks them into season config; prompt generation pins refs to that set.
- 4.2 **Season bible**: a persistent per-season story document (extends the
  prompt-hints precedent into a full markdown doc, e.g.
  `<season>/prompt/bible.md`) — characters, arcs, setting, recurring
  motifs, episode-order references. The prompts workflow treats it as canon
  so episodes reference each other instead of being isolated.
- 4.3 **Consistent post-grade**: a mild normalization pass (ffmpeg `eq`/LUT +
  light grain) applied identically to all final clips in 7c so provider
  output variance does not make episodes look like different shows.

---

## 5. Distribution polish (first seconds + thumbnails)

**Problem:** social retention is won or lost in the first ~1.5s, and feed
presentation (thumbnails) is currently whatever frame happens to be first.

**Proposal:**

- 5.1 **Hook shot**: the episode head gets a dedicated opener prompt
  (high-motion / high-contrast, from the shot list in #1); the prompts
  workflow marks shot 1 as `hook` and biases camera/action descriptions.
- 5.2 **Poster-frame extraction**: pick the best-looking frame per episode
  (vision-LLM picks among ffmpeg-sampled frames, reusing #3.2 infrastructure)
  and save it as `<season>/video/<season>-<episode>.thumb.jpg` for upload.
- 5.3 **Per-account output presets**: named presets in account config
  (aspect-ratio variants 9:16 / 4:5 / 1:1 via center crop, caption length,
  hashtag sets) selectable at run time; feed them into caption/hashtag
  generation (#2.3) and crop filters.

---

## 6. Season-level narrative ordering

**Problem:** episodes are generated per-segment; nothing plans the season as
a story arc with intentional pacing across episodes.

**Proposal:**

- 6.1 A season planning pass (extends the existing prompts prior-arc reuse)
  that assigns each episode a narrative beat (setup / escalation / climax /
  resolution) informed by the song's section energy curve; store the plan in
  the season config area and surface it in the prompts UI for review/edit.
- 6.2 Cross-episode continuity refs: recurring character outfits/locations
  locked via the bible (#4.2) so adjacent episodes visually rhyme.

---

## 7. Generation cache (never re-pay for unchanged inputs)

**Problem:** any manifest reset or re-run re-submits prompts that the
provider already produced identically.

**Proposal:**

- 7.1 Cache key = `sha256(prompt + sorted ref image hashes + model +
  resolution + aspect_ratio + seed)`; provider results stored under
  `<season>/video/cache/`. A matching key reuses the existing file instead
  of submitting (copy into the episode slot, update the manifest).
- 7.2 UI shows cache-hit vs fresh generations in the episode inspector so
  the spend story is visible.

---

## 8. (Later) analytics feedback loop

- 8.1 Optional ingestion of per-post platform metrics (views, retention,
  likes) into `project/<account>/analytics.json`.
- 8.2 Feed aggregated "what worked" signals back into prompt hints for
  future seasons (explicit, human-approved step — not silent auto-tuning).

---

## Suggested order

1. **#1 + #2 together** — shots give edit points, lyrics give the muted-viewer
   layer; both reuse madmom/ASR/snapping code that already exists.
2. **#7** immediately after (cheap insurance while shot-generation multiplies
   credit spend).
3. **#3** next (quality control + cost control for the shot workflow).
4. **#4 / #5 / #6** in any order as the show matures; **#8** last.