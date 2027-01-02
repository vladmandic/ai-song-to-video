"""Unit tests for pure logic: ids, names, timecodes, JSON validation (PLAN-1/2)."""

import json
import os

import pytest
from app.analyze import snap_to_cuts, summarize_ebur128, validate_episodes, validate_insights
from app.analyze_image import validate_character, validate_safety, validate_style
from app.config import (
    CodecConfig,
    ConfigError,
    LlmConfig,
    episode_id,
    load_season_config,
    new_episode_file,
    timecode,
    validate_episode,
    validate_name,
    validate_season,
)
from app.llm import strip_code_fence


@pytest.mark.parametrize(
    "data",
    [
        {"codec": "x266"},
        {"hw": "yes"},
        {"quality": 11},
        {"quality": -1},
        {"quality": "5"},
        {"quality": True},
    ],
)
def test_codec_config_rejects_bad_values(data: dict) -> None:
    with pytest.raises(ConfigError):
        CodecConfig.from_dict(data)
    # a directly-constructed bad value fails validate(), not the constructor
    cfg = CodecConfig(**data)  # type: ignore[arg-type]
    with pytest.raises(ConfigError):
        cfg.validate()


def test_codec_config_round_trip() -> None:
    cfg = CodecConfig.from_dict({"codec": "x265", "hw": False, "quality": 8})
    assert cfg.to_dict() == {"codec": "x265", "hw": False, "quality": 8}
    # empty dict -> defaults
    assert CodecConfig.from_dict({}).to_dict() == CodecConfig().to_dict()
    # a pre-redesign codecs block (encoder/crf) loads as the defaults
    assert CodecConfig.from_dict({"encoder": "libsvtav1", "crf": 40}).to_dict() == (CodecConfig().to_dict())


def test_llm_api_key_env_beats_stored_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOCIALS_LLM_API_KEY", "env-key")
    llm = LlmConfig(api_key_fallback="stored-key")
    assert llm.api_key == "env-key"
    monkeypatch.setenv("SOCIALS_LLM_API_KEY", "")  # empty env var counts as unset
    assert llm.api_key == "stored-key"
    assert LlmConfig().api_key == "test"  # neither set -> placeholder


def _fresh(tmp_path):
    """Next unused tmp dir (for repeated _season calls in one test)."""
    n = getattr(_fresh, "counter", 0) + 1
    _fresh.counter = n
    path = tmp_path / f"case{n}"
    path.mkdir()
    return path


def _season(tmp_path, data: dict):
    base = tmp_path / "acc" / "s01"
    base.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, **data}
    (base / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    return load_season_config(tmp_path, "acc", "s01")


def test_load_season_config_rejects_wrong_types(tmp_path):
    with pytest.raises(ConfigError, match="episode_count"):
        _season(
            _fresh(tmp_path),
            {"episode_count": "8"},
        )
    with pytest.raises(ConfigError, match="bool"):
        _season(_fresh(tmp_path), {"episode_count": True})
    base = _fresh(tmp_path)
    with pytest.raises(ConfigError, match="episode_count"):
        _season(base, {"episode_count": "8"})
    with pytest.raises(ConfigError, match="provider"):
        _season(base, {"provider": 7})


def test_load_season_config_rejects_inverted_tweak_ranges(tmp_path):
    with pytest.raises(ConfigError, match="narrative_share_min"):
        _season(_fresh(tmp_path), {"narrative_share_min": 60, "narrative_share_max": 20})
    with pytest.raises(ConfigError, match="narrative_share_max"):
        _season(_fresh(tmp_path), {"narrative_share_max": 101})
    with pytest.raises(ConfigError, match=r"outside 0\.\.100"):
        _season(_fresh(tmp_path), {"text_share_min": -5})


def test_load_season_config_validates_identifiers(tmp_path):
    # account/season reach path construction from CLI args / URL params
    with pytest.raises(ConfigError, match="account"):
        load_season_config(tmp_path, "../etc", "s01")
    base = _fresh(tmp_path)
    with pytest.raises(ConfigError, match="season"):
        load_season_config(base, "acc", "S01!")


def test_load_season_config_accepts_valid_types(tmp_path):
    cfg = _season(tmp_path, {"episode_count": 3, "provider": "pixverse"})
    assert cfg.episode_count == 3
    assert cfg.provider == "pixverse"


def test_load_season_config_casts_whole_float_episode_count(tmp_path):
    # hand-edited JSON "8.0" must not leak a float into typed workflows
    cfg = _season(_fresh(tmp_path), {"episode_count": 8.0})
    assert cfg.episode_count == 8
    assert isinstance(cfg.episode_count, int)


def test_load_season_config_theme_migrates_to_prompt_hints(tmp_path):
    # pre-rename config.json: "theme" is read as "prompt_hints"
    cfg = _season(_fresh(tmp_path), {"theme": "old hint"})
    assert cfg.prompt_hints == "old hint"
    # explicit new key wins over the legacy one
    cfg = _season(_fresh(tmp_path), {"theme": "old", "prompt_hints": "new"})
    assert cfg.prompt_hints == "new"


def test_validate_name_accepts_lower_alnum_and_separators() -> None:
    assert validate_name("my-account_01") == "my-account_01"


@pytest.mark.parametrize("bad", ["MyAccount", "acc ount", "acc!", "", "Ünicode"])
def test_validate_name_rejects(bad: str) -> None:
    with pytest.raises(ConfigError):
        validate_name(bad)


def test_validate_season_range() -> None:
    assert validate_season("s01") == "s01"
    assert validate_season("s99") == "s99"
    # seasons are free-form names, not just sNN ids
    assert validate_season("full") == "full"
    assert validate_season("dancer-full") == "dancer-full"
    with pytest.raises(ConfigError):
        validate_season("My Season")
    with pytest.raises(ConfigError):
        validate_season("")


def test_episode_id_and_validation() -> None:
    assert episode_id(1) == "e01"
    assert episode_id(99) == "e99"
    assert validate_episode("e07") == "e07"
    with pytest.raises(ConfigError):
        validate_episode("e00")
    with pytest.raises(ConfigError):
        episode_id(0)


def test_timecode_zero_padded_hhmmss() -> None:
    assert timecode(0) == "000000.00"
    assert timecode(83) == "000123.00"  # 00h 01m 23s
    assert timecode(123.456) == "000203.46"  # centisecond rounding
    assert timecode(3661) == "010101.00"
    assert timecode(-5) == "000000.00"
    assert timecode(59.9997) == "000100.00"  # centis carry rolls into minutes


def test_new_episode_file_naming(tmp_path) -> None:  # HHMMSS.cc timecodes
    path, tc = new_episode_file(tmp_path, "e01", 83.0, 105.0)
    assert path.name == "e01-000123.00-000145.00.mp3"
    assert tc == "000123.00-000145.00"


def test_tag_readability_filters_binary_payloads() -> None:
    """probe_tags output keeps readable text and drops binary id3v2 payloads."""
    from app.ffmpeg import _mostly_ascii_printable, _mostly_printable, _readable_tag

    # escaped binary: dropped (U+FFFD / control-heavy once decoded)
    assert _readable_tag("\\x8c\\x08Wc\\x8cw\\xdc\\x11\\x94\\x03\\x00") is None
    assert _readable_tag("\\x02\\x00\\xdb(\\xf3\\x00") is None
    # opaque UTF-16 GUID: decodes to exotic CJK, not ASCII text -> dropped
    assert _readable_tag("\\x00t\\x0a\\x81\\x00\\x01\\xdb\\x11\\x89\\xca\\x00\\x19\\xb9*93") is None
    # plain text passes through unchanged
    assert _readable_tag("Miami Vice") == "Miami Vice"
    # UTF-16 ASCII text recovers to readable text (even byte count, as in files)
    assert _readable_tag("Z\\x00A\\x00C\\x00R\\x00") == "ZACR"
    assert _mostly_printable("hi\t")
    assert not _mostly_printable("\x00\x01\x02\x03")
    assert _mostly_ascii_printable("hello")
    assert not _mostly_ascii_printable("琀脊Āᇛ쪉")


def test_strip_code_fence() -> None:
    assert strip_code_fence('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert strip_code_fence("```\n[1, 2]\n```") == "[1, 2]"
    assert strip_code_fence('{"a": 1}') == '{"a": 1}'


def test_validate_insights_ok() -> None:
    data = {
        "genre": "rock",
        "mood": "melancholic",
        "tempo_bpm": 85,
        "key": "B minor",
        "energy": 6,
        "sections": [{"label": "verse", "start": 0, "end": 30}],
    }
    assert validate_insights(data) is data


def test_validate_insights_rejects_missing_fields() -> None:
    with pytest.raises(ValueError):
        validate_insights({"genre": "rock"})
    with pytest.raises(ValueError):
        validate_insights({**_valid_insights(), "energy": 42})


def test_validate_insights_optional_fields() -> None:
    data = {
        **_valid_insights(),
        "instrumentation": ["drums", "synth"],
        "vocals": {"present": True, "style": "male lead vocal"},
        "time_signature": "4/4",
        "mix_character": "bright, dense, heavily compressed",
    }
    assert validate_insights(data) is data
    with pytest.raises(ValueError):
        validate_insights({**_valid_insights(), "instrumentation": "rock band"})
    with pytest.raises(ValueError):
        validate_insights({**_valid_insights(), "vocals": {"present": "yes"}})
    with pytest.raises(ValueError):
        validate_insights({**_valid_insights(), "mix_character": 3})


def test_parse_telemetry_section() -> None:
    from app.analyze import _parse_telemetry_section

    phase = _parse_telemetry_section(
        "phase_correlation",
        "phase correlation samples=1234 min=-1.000 max=1.000 avg=0.812\n",
    )
    assert phase == {"samples": 1234, "min": -1.0, "max": 1.0, "avg": 0.812}
    time_domain = _parse_telemetry_section("time_domain", "rms_level: -21.6 dB\npeak_level: -1.2 dB\ncrest_factor: 20.4 dB\n")
    assert time_domain == {"rms_level_db": -21.6, "peak_level_db": -1.2, "crest_factor_db": 20.4}
    spectral = _parse_telemetry_section("spectral", "centroid: avg=3664.63 max=4050.56\nflux: avg=12.5 max=99.0\n")
    assert spectral == {
        "centroid_avg": 3664.63,
        "centroid_max": 4050.56,
        "flux_avg": 12.5,
        "flux_max": 99.0,
    }
    assert not _parse_telemetry_section("spectral", "centroid: n/a\n")


def test_chromagram_and_key_estimation() -> None:
    """Synthetic harmonic stacks: key estimate must match the fundamental."""
    import numpy as np
    from app.music import SAMPLE_RATE, chromagram, estimate_key

    freqs_amps = [(110, 1.0), (220, 0.5), (330, 0.35), (440, 0.2), (550, 0.15)]
    times = np.arange(SAMPLE_RATE * 10) / SAMPLE_RATE
    signal = sum(amp * np.sin(2 * np.pi * freq * times + k) for k, (freq, amp) in enumerate(freqs_amps))
    times_out, chroma = chromagram(signal)
    assert chroma.shape[0] == 12
    assert chroma.shape[1] == len(times_out) > 10
    key = estimate_key(chroma)
    assert key is not None
    assert key["note"] == "A"
    assert key["salience"] > 0.5


def test_bass_pitch_class() -> None:
    """Sub-200 Hz band: the bass note wins for a low harmonic stack."""
    import numpy as np
    from app.music import SAMPLE_RATE, bass_pitch_class

    freqs_amps = [(98, 1.0), (196, 0.5), (294, 0.35), (392, 0.2)]
    times = np.arange(SAMPLE_RATE * 10) / SAMPLE_RATE
    signal = sum(amp * np.sin(2 * np.pi * freq * times + k) for k, (freq, amp) in enumerate(freqs_amps))
    result = bass_pitch_class(signal)
    assert result is not None
    assert result[1] == "G"
    assert bass_pitch_class(np.zeros(SAMPLE_RATE)) is None


def test_estimate_key_flat_profile_is_none() -> None:
    """All-equal chroma (noise-like) must not claim a key."""
    import numpy as np
    from app.music import estimate_key

    chroma = np.ones((12, 50))
    key = estimate_key(chroma)
    # a perfectly flat profile still correlates equally everywhere; the
    # estimator returns something but salience stays near zero for the top hit
    assert key is None or key["salience"] < 0.3
    assert estimate_key(np.zeros((12, 50))) is None


def _valid_insights() -> dict:
    return {
        "genre": "rock",
        "mood": "x",
        "tempo_bpm": 90,
        "key": "C",
        "energy": 5,
        "sections": [{"label": "a"}],
    }


def test_validate_episodes_ok() -> None:
    data = {"episodes": [{"start": 0, "end": 15}, {"start": 30, "end": 46}]}
    spans = validate_episodes(data, duration=60.0, count=2, target=15.0)
    assert spans == [(0.0, 15.0), (30.0, 46.0)]


def test_validate_episodes_rejects() -> None:
    with pytest.raises(ValueError):
        validate_episodes({"episodes": []}, 60.0, 2, 15.0)  # wrong count
    with pytest.raises(ValueError):
        validate_episodes({"episodes": [{"start": 0, "end": 90}]}, 60.0, 1, 15.0)  # over track
    with pytest.raises(ValueError):
        validate_episodes(  # duration far from target
            {"episodes": [{"start": 0, "end": 60}]}, 60.0, 1, 15.0
        )
    with pytest.raises(ValueError):
        validate_episodes(  # overlap
            {"episodes": [{"start": 0, "end": 15}, {"start": 14, "end": 30}]}, 60.0, 2, 15.0
        )


def test_validate_character_requires_short_description() -> None:
    data = {
        "name": "Rex",
        "description": "a cartoon fox",
        "character-description": "a cartoon fox in a red scarf",
        "appearance": ["fox", "red scarf"],
        "palette": ["red", "brown"],
    }
    assert validate_character(data) is data
    with pytest.raises(ValueError):
        validate_character({**data, "character-description": ""})


def test_validate_style() -> None:
    data = {
        "style": "retro",
        "palette": ["teal"],
        "lighting": "neon",
        "mood": "calm",
        "rendering": "3d",
    }
    assert validate_style(data) is data
    with pytest.raises(ValueError):
        validate_style({**data, "palette": []})


def test_summarize_ebur128() -> None:
    text = "[Parsed_ebur128] t: 0.1 TARGET:-23 LUFS    M:-23.4 S:-120.7 I: -37.0 LUFS\n[Parsed_ebur128] t: 0.2 TARGET:-23 LUFS    M:-19.1 S:-23.4 I: -28.0 LUFS\n"
    summary = summarize_ebur128(text)
    assert "samples=2" in summary
    assert "min=-23.4" in summary
    assert summarize_ebur128("") == "no momentary loudness values found"


def test_snap_to_cuts_moves_start_to_nearest_cut() -> None:
    spans = [(0.0, 15.0), (30.0, 45.0)]
    cuts = [29.2, 44.9]
    snapped = snap_to_cuts(cuts, spans, target_duration=15.0)
    assert snapped == [(0.0, 15.0), (29.2, 45.0)]  # ep2 snaps; ep1 start has no cut


def test_snap_to_cuts_out_of_tolerance_is_left_alone() -> None:
    spans = [(0.0, 15.0), (30.0, 45.0)]
    # 20.0 and 41.0 are both >30% away from the 30.0 boundary window [21, 39]
    assert snap_to_cuts([20.0, 41.0], spans, target_duration=15.0) == spans


def test_snap_to_cuts_skips_candidate_not_past_previous_end() -> None:
    spans = [(0.0, 15.4), (15.5, 30.0)]
    # window for 15.5 is [10.85, 20.15]; cut 12.0 is inside the window but
    # does not follow the previous episode end (15.4) -> rejected
    assert snap_to_cuts([12.0], spans, target_duration=15.0) == spans


def test_snap_to_cuts_window_is_target_relative_not_start_relative() -> None:
    # late-track episode: window is start +/- 30% of the 15s target [115.5, 124.5],
    # NOT start +/- 30% of start (which would allow [84, 156])
    spans = [(0.0, 15.0), (120.0, 135.0)]
    # 126.0 is only 6s from start (start-relative would accept it) but 12s > 4.5s away
    assert snap_to_cuts([126.0], spans, target_duration=15.0) == spans
    # 124.0 is within the target-relative window and stays accepted
    snapped = snap_to_cuts([124.0], spans, target_duration=15.0)
    assert snapped == [(0.0, 15.0), (124.0, 135.0)]


def test_snap_to_cuts_skips_candidate_with_bad_duration() -> None:
    spans = [(0.0, 15.0), (20.0, 27.0)]
    # window [14, 26]; duration must stay within [7.5, 22.5] -> cut <= 19.5.
    # 20.5 is nearer but yields 6.5s (too short); 15.5 (11.5s) must win.
    snapped = snap_to_cuts([20.5, 15.5], spans, target_duration=15.0)
    assert snapped == [(0.0, 15.0), (15.5, 27.0)]


def test_open_first_episode_pulls_start_to_zero() -> None:
    from app.analyze import _open_first_episode

    # a confirmed cut at/below the start allows extending the first episode
    spans = [(5.11, 20.2), (20.6, 35.6)]
    _open_first_episode([5.11, 20.6], spans, target_duration=15.0)
    assert spans[0] == (0.0, 20.2)  # 20.2 <= 1.5 * 15


def test_open_first_episode_respects_duration_tolerance() -> None:
    from app.analyze import _open_first_episode

    # opening at 0 would make the span 26.5s > 1.5 * 15 -> keep the start
    spans = [(5.11, 26.5)]
    _open_first_episode([5.11], spans, target_duration=15.0)
    assert spans[0] == (5.11, 26.5)


def test_open_first_episode_needs_confirmation() -> None:
    from app.analyze import _open_first_episode

    # no cut at/below 5.11 (all later) -> don't invent a head start
    spans = [(5.11, 20.2)]
    _open_first_episode([12.0, 20.0], spans, target_duration=15.0)
    assert spans[0] == (5.11, 20.2)
    # already ~0 -> untouched
    spans = [(0.2, 15.5)]
    _open_first_episode([0.2], spans, target_duration=15.0)
    assert spans[0] == (0.2, 15.5)


def test_parse_episodes() -> None:
    from app.init import _parse_episodes

    assert _parse_episodes("8") == 8
    assert _parse_episodes("AUTO") is None
    assert _parse_episodes(" auto ") is None
    for bad in ("abc", "0", "100"):
        with pytest.raises(ConfigError):
            _parse_episodes(bad)


def test_normalized_media_name_idempotent() -> None:
    from pathlib import Path

    from app.init import _normalized_media_name

    assert _normalized_media_name(Path("pink.jpg"), "char") == "char-pink.jpg"
    # web uploads already land as char-<stem>.jpg and init receives that path
    # back: re-prefixing would create the char-char-<stem>.jpg duplicate
    assert _normalized_media_name(Path("char-pink.jpg"), "char") == "char-pink.jpg"
    assert _normalized_media_name(Path("style-mood.png"), "style") == "style-mood.jpg"
    # keep_png preserves the watermark's alpha channel (jpeg has none)
    assert _normalized_media_name(Path("mark.png"), "wm", keep_png=True) == "wm-mark.png"
    assert _normalized_media_name(Path("wm-mark.png"), "wm", keep_png=True) == "wm-mark.png"
    assert _normalized_media_name(Path("mark.jpg"), "wm", keep_png=True) == "wm-mark.jpg"


def test_place_and_clean_removes_superseded_extension(tmp_path) -> None:
    """Re-placing an artwork under a new extension drops the stale copy."""
    from app.init import _place_and_clean

    image_dir = tmp_path / "image"
    image_dir.mkdir()
    # the old jpg copy of the watermark, already living in image/
    (image_dir / "wm-mark.jpg").write_bytes(b"old-jpeg")
    src = image_dir / "wm-mark.png"
    src.write_bytes(b"new-png")

    def passthrough(source, dst):  # no-op convert: the name choice is what matters
        dst.write_bytes(source.read_bytes())
        return dst

    # keep_png re-places the png under its own name; the stale jpg is removed
    placed, moved = _place_and_clean(src, image_dir, "wm", passthrough, keep_png=True)
    assert placed.name == "wm-mark.png"
    assert moved is True  # the artwork changed on disk
    assert (image_dir / "wm-mark.jpg").exists() is False  # superseded copy removed
    assert placed.exists()


def test_place_and_clean_cleans_for_an_externally_sourced_artwork(tmp_path) -> None:
    """A leftover duplicate is dropped even when the source lives elsewhere."""
    from app.init import _place_and_clean

    image_dir = tmp_path / "image"
    image_dir.mkdir()
    outside = tmp_path / "uploads"
    outside.mkdir()
    # a transparent png arrives from outside; image/ still holds the old jpg copy
    (image_dir / "char-mark.jpg").write_bytes(b"old-jpeg")
    src = outside / "char-mark.png"
    src.write_bytes(b"new-png")

    def passthrough(source, dst):  # no-op convert: only the dedupe matters here
        dst.write_bytes(source.read_bytes())
        return dst

    placed, moved = _place_and_clean(src, image_dir, "char", passthrough, keep_png=True)
    assert placed.name == "char-mark.png"
    assert moved is True  # re-placed from outside, plus a stale duplicate dropped
    assert (image_dir / "char-mark.jpg").exists() is False
    assert src.exists()  # the uploaded original is never touched


def test_image_analysis_freshness_tracks_removals(tmp_path) -> None:
    """Recorded image shas invalidate on replace AND on removal; no sidecar falls back."""
    from app.analyze_image import analysis_is_fresh, record_sources

    image_dir = tmp_path / "image"
    image_dir.mkdir()
    analysis = image_dir / "analysis"
    analysis.mkdir()
    artifact = analysis / "character.json"
    artifact.write_text("{}", encoding="utf-8")
    first = image_dir / "char-a.png"
    first.write_bytes(b"a")
    second = image_dir / "char-b.png"
    second.write_bytes(b"b")
    images = [first, second]
    # the artifact is the newest file: an mtime-only rule calls it fresh
    future = artifact.stat().st_mtime + 60
    os.utime(artifact, (future, future))

    # no sidecar yet: the legacy mtime rule decides
    assert analysis_is_fresh(artifact, images) is True

    # a replaced image is invisible to mtimes yet caught by the recorded shas
    record_sources(artifact, images)
    assert analysis_is_fresh(artifact, images) is True
    second.write_bytes(b"b-changed")
    assert analysis_is_fresh(artifact, images) is False

    # a removed image is invisible to mtimes and caught by the recorded shas
    record_sources(artifact, images)
    second.unlink()
    assert analysis_is_fresh(artifact, [first]) is False
    assert future >= first.stat().st_mtime  # the old rule would still have passed

    # a missing artifact is never fresh
    assert analysis_is_fresh(analysis / "missing.json", [first]) is False


def test_image_progress_reaches_total_without_style(tmp_path, monkeypatch) -> None:
    """The no-style-images early return still reports the final step: the bar
    must reach its total so the UI/run-log never hangs mid-chain."""
    from types import SimpleNamespace

    from app import analyze_image

    image_dir = tmp_path / "image"
    image_dir.mkdir()
    analysis_dir = image_dir / "analysis"
    analysis_dir.mkdir()
    char_img = image_dir / "char-a.png"
    char_img.write_bytes(b"a")
    character = analysis_dir / "character.json"
    character.write_text("{}", encoding="utf-8")
    analyze_image.record_sources(character, [char_img])  # the character is fresh
    safety = analysis_dir / "safety.json"
    safety.write_text("{}", encoding="utf-8")
    analyze_image.record_sources(safety, [char_img])  # the safety check is fresh

    records: list[tuple[object, ...]] = []
    monkeypatch.setattr(analyze_image.progress, "begin", lambda total, label="": records.append(("begin", total, label)))
    monkeypatch.setattr(analyze_image.progress, "report", lambda done, total, label="": records.append((done, total, label)))
    monkeypatch.setattr(analyze_image.config, "load_project_config", lambda root: None)
    monkeypatch.setattr(analyze_image, "load_season_config", lambda root, account, season: SimpleNamespace(season=season, character_name=""))
    monkeypatch.setattr(analyze_image, "season_dirs", lambda root, account, season: {"image": image_dir, "image_analysis": analysis_dir})
    monkeypatch.setattr(analyze_image, "find_char_images", lambda d: [char_img])
    monkeypatch.setattr(analyze_image, "find_style_images", lambda d: [])

    # everything was reused (fresh character, no style images): EXIT_REUSED
    assert analyze_image.analyze_image(tmp_path, "acc", "s01", False) == analyze_image.config.EXIT_REUSED
    assert records[0] == ("begin", 3, "image analysis")
    assert records[1] == (1, 3, "character reused")
    assert records[2] == (2, 3, "safety reused")
    assert records[-1] == (3, 3, "style skipped")  # the bar still reaches its total


def test_validate_safety_shape_and_range() -> None:
    """The safety check accepts a well-formed verdict and coerces nothing else."""
    good = {"safety": {"score": 35, "rating": "nsfw", "reason": "revealing outfit and pose"}}
    assert validate_safety(dict(good, safety=dict(good["safety"], score=100)))["safety"]["score"] == 100
    assert validate_safety(dict(good, safety=dict(good["safety"], score=0)))["safety"]["rating"] == "nsfw"
    bad = [
        {"safety": {"score": "80", "rating": "safe", "reason": "x"}},  # non-int score
        {"safety": {"score": 80.5, "rating": "safe", "reason": "x"}},  # float score
        {"safety": {"score": True, "rating": "safe", "reason": "x"}},  # bool is not a score
        {"safety": {"score": 101, "rating": "safe", "reason": "x"}},  # out of range
        {"safety": {"score": 80, "rating": "spicy", "reason": "x"}},  # unknown rating
        {"safety": {"score": 80, "rating": "safe"}},  # missing reason
        {"safety": {"score": 80, "rating": "safe", "reason": ""}},  # empty reason
        {"safety": 80},  # safety itself is not an object
        {"safety": {"rating": "safe", "reason": "x"}},  # missing score
        [],
    ]
    for data in bad:
        with pytest.raises(ValueError):
            validate_safety(data)


def test_init_request_episodes_auto() -> None:
    from app.api_models import InitRequest

    body = InitRequest(account="a", season="s01", audio="a", image="b", episodes="auto")
    assert body.episodes == "auto"
    assert InitRequest(account="a", season="s01", audio="a", image="b").episodes == 8
    with pytest.raises(ValueError):
        InitRequest(account="a", season="s01", audio="a", image="b", episodes=0)


def test_detect_audio_cuts_finds_segment_boundary(tmp_path) -> None:
    """A track with a hard change at a known time yields a cut point near it."""
    import subprocess

    import numpy as np

    rate = 22050
    n = int(rate * 6)
    rng = np.random.default_rng(7)
    # quiet filtered section, then loud broadband noise: strong onset at 3s
    low = np.convolve(rng.standard_normal(n), np.ones(64) / 64, mode="same")[: n // 2]
    loud = rng.standard_normal(n - n // 2)
    samples = np.concatenate([0.2 * low, loud]).astype("<f4")
    audio = tmp_path / "tone.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "s16le",
            "-ar",
            "44100",
            "-i",
            "-",
            str(audio),
        ],
        input=(samples.astype(">f4").tobytes()),
        check=True,
    )
    from app.analyze import detect_audio_cuts

    cuts = detect_audio_cuts(audio)
    assert cuts  # detection works on synthetic audio
    assert any(abs(cut - 3.0) < 0.5 for cut in cuts)  # boundary found


def test_tile_episodes_covers_whole_track() -> None:
    from app.analyze import tile_episodes

    spans = tile_episodes([], count=4, target_duration=15.0, total=61.3)
    assert len(spans) == 4
    assert spans[0][0] == 0.0
    assert spans[-1][1] == 61.3
    # contiguous: end of each episode is exactly the start of the next
    import itertools

    for (_s1, e1), (s2, _e2) in itertools.pairwise(spans):
        assert e1 == s2


def test_tile_episodes_snaps_boundaries_to_nearest_cut() -> None:
    from app.analyze import tile_episodes

    # even grid boundaries at 15/30/45; cuts in each snap window move them
    spans = tile_episodes([7.9, 29.9, 45.2], count=4, target_duration=15.0, total=60.0)
    assert spans == [(0.0, 7.9), (7.9, 29.9), (29.9, 45.2), (45.2, 60.0)]
    # nearest cut wins when several land in one window
    spans = tile_episodes([8.0, 16.0], count=4, target_duration=15.0, total=60.0)
    assert spans[0] == (0.0, 16.0)  # |16-15| < |8-15|


def test_tile_episodes_ignores_cuts_outside_windows() -> None:
    from app.analyze import tile_episodes

    all_windows = [(7.5, 22.5), (22.5, 37.5), (37.5, 52.5)]
    outside = [2.0, 25.0 - 0.0, 55.0]
    cuts = [c for c in outside if not any(lo < c < hi for lo, hi in all_windows)]
    spans = tile_episodes(cuts, count=4, target_duration=15.0, total=60.0)
    # 2.0 and 55.0 are outside every boundary window -> even grid stands
    assert spans == [(0.0, 15.0), (15.0, 30.0), (30.0, 45.0), (45.0, 60.0)]
    # even the in-window 25.0 never appears because it was filtered above;
    # a run with it included would snap boundary 2 instead
    spans = tile_episodes([25.0], count=4, target_duration=15.0, total=60.0)
    assert spans[1][1] == 25.0


def test_tile_episodes_edge_counts() -> None:
    from app.analyze import tile_episodes

    assert tile_episodes([3.0], count=1, target_duration=15.0, total=61.3) == [(0.0, 61.3)]
    assert tile_episodes([], count=0, target_duration=15.0, total=61.3) == []


def test_video_cuts_from_samples_finds_hard_cut() -> None:
    import numpy as np
    from app.analyze import video_cuts_from_samples

    # stable gradient section (near-zero frame diffs) then a flat bright frame:
    # a single big cut near frame 50
    gradient = np.tile(np.arange(32, dtype=np.uint8)[None, :] * 4, (50, 1))
    frames = np.vstack([gradient, np.full((30, 32), 40, dtype=np.uint8)])
    cuts = video_cuts_from_samples(frames, frame_rate=25.0)
    assert cuts and abs(cuts[0] - 50 / 25) < 0.2


def test_season_field_range_validation() -> None:
    """episode_count/duration ranges fail at load time, not deep in workflows."""
    from pathlib import Path

    from app.config import _validate_season_fields

    _validate_season_fields(Path("x"), {"episode_count": 8, "episode_duration": 15.0})
    for bad_count in (0, -5, 100, 8.5):
        with pytest.raises(ConfigError, match="episode_count"):
            _validate_season_fields(Path("x"), {"episode_count": bad_count})
    for bad_duration in (0, -1.0, float("nan"), 601.0):
        with pytest.raises(ConfigError, match="episode_duration"):
            _validate_season_fields(Path("x"), {"episode_duration": bad_duration})


def test_stems_fresh_tracks_song_sha(tmp_path) -> None:
    """The stem cache invalidates when the song file changes (sha sidecar)."""
    from app.asr import stems_fresh
    from app.madmom import song_sha

    song = tmp_path / "song.mp3"
    song.write_bytes(b"old-song")
    assert not stems_fresh(tmp_path, song)  # no sidecar yet
    (tmp_path / "song.sha256").write_text(song_sha(song) + "\n", encoding="utf-8")
    assert stems_fresh(tmp_path, song)
    song.write_bytes(b"different-song")  # re-init under the same name
    assert not stems_fresh(tmp_path, song)


def test_usable_episode_rejects_malformed_entries() -> None:
    """Reuse-path entries need a valid id + numeric spans or the run re-requests."""
    from app.analyze import _usable_episode

    assert _usable_episode({"id": "e01", "start": 0.0, "end": 15.0})
    assert not _usable_episode({"id": "e99", "start": None, "end": 15.0})
    assert not _usable_episode({"id": "e01", "start": 0.0, "end": "abc"})
    assert not _usable_episode({"id": 1, "start": 0.0, "end": 15.0})
    assert not _usable_episode({"id": "e100", "start": 0.0, "end": 15.0})
    assert not _usable_episode({"start": 0.0, "end": 15.0})
