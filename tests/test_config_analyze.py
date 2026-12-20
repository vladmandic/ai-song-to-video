"""Unit tests for pure logic: ids, names, timecodes, JSON validation (PLAN-1/2)."""

import json

import pytest
from app.analyze import summarize_ebur128, validate_episodes, validate_insights
from app.analyze_image import validate_character, validate_style
from app.config import (
    ConfigError,
    episode_id,
    load_season_config,
    new_episode_file,
    timecode,
    validate_episode,
    validate_name,
    validate_season,
)
from app.llm import strip_code_fence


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


def test_load_season_config_accepts_valid_types(tmp_path):
    cfg = _season(tmp_path, {"episode_count": 3, "provider": "pixverse"})
    assert cfg.episode_count == 3
    assert cfg.provider == "pixverse"


def test_validate_name_accepts_lower_alnum_and_separators() -> None:
    assert validate_name("my-account_01") == "my-account_01"


@pytest.mark.parametrize("bad", ["MyAccount", "acc ount", "acc!", "", "Ünicode"])
def test_validate_name_rejects(bad: str) -> None:
    with pytest.raises(ConfigError):
        validate_name(bad)


def test_validate_season_range() -> None:
    assert validate_season("s01") == "s01"
    assert validate_season("s99") == "s99"
    with pytest.raises(ConfigError):
        validate_season("s00")
    with pytest.raises(ConfigError):
        validate_season("s100")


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
    text = (
        "[Parsed_ebur128] t: 0.1 TARGET:-23 LUFS    M:-23.4 S:-120.7 I: -37.0 LUFS\n"
        "[Parsed_ebur128] t: 0.2 TARGET:-23 LUFS    M:-19.1 S:-23.4 I: -28.0 LUFS\n"
    )
    summary = summarize_ebur128(text)
    assert "samples=2" in summary
    assert "min=-23.4" in summary
    assert summarize_ebur128("") == "no momentary loudness values found"
