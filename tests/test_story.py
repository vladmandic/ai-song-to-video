"""Story-mode tests (docs/PLAN-9.md): season config validation, the story
init path (derived episode plan), and the re-init server workflow helper.

No ffmpeg/LLM/network: initialize's media tools + endpoint ping are fakes.
"""

# fixture names shadow the modules they build (same convention as the other
# test modules)
# pylint: disable=redefined-outer-name

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app import config, init
from app.config import ConfigError


def _fake_media(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip real ffmpeg work and the LLM endpoint ping inside initialize()."""

    def fake_normalize_image(src: Path, dst: Path) -> Path:
        dst.write_bytes(src.read_bytes())
        return dst

    monkeypatch.setattr(init.ffmpeg_tools, "ensure_available", lambda: None)
    monkeypatch.setattr(init.ffmpeg_tools, "normalize_image", fake_normalize_image)
    monkeypatch.setattr(init.ffmpeg_tools, "normalize_song", lambda src, dst: dst)
    monkeypatch.setattr(init.llm_tools, "ping", lambda llm: True)


def _story_args(tmp_path: Path, **overrides) -> list[str]:
    argv = [
        "--project-root",
        str(tmp_path),
        "--account",
        "acc",
        "--season",
        "s01",
        "--image",
        str(tmp_path / "char.png"),
        "--mode",
        "story",
        "--total-duration",
        "100",
        "--episode-duration",
        "15",
    ]
    (tmp_path / "char.png").write_bytes(b"fake-image")
    for key, value in overrides.items():
        argv += [f"--{key.replace('_', '-')}", str(value)]
    return argv


def test_story_init_writes_derived_episode_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_media(monkeypatch)
    init.initialize(init.build_parser().parse_args(_story_args(tmp_path)))
    root = tmp_path
    cfg = config.load_season_config(root, "acc", "s01")
    assert cfg.mode == "story"
    assert cfg.story_total_duration == 100.0
    # ceil(100 / 15) = 7: the season covers the declared total
    assert cfg.episode_count == 7
    assert cfg.song == "" and cfg.song_file == ""
    episodes = json.loads((config.season_dirs(root, "acc", "s01")["analysis"] / "episodes.json").read_text())
    entries = episodes["episodes"]
    assert len(entries) == 7
    assert [e["id"] for e in entries] == [f"e{i:02d}" for i in range(1, 8)]
    # deterministic windows, no audio segment files anywhere in the plan
    for i, entry in enumerate(entries):
        assert entry["start"] == i * 15
        assert entry["end"] == (i + 1) * 15
        assert "file" not in entry
    # no song was placed in audio/
    assert not any((config.season_dirs(root, "acc", "s01")["audio"]).glob("*.mp3"))


def test_story_init_story_fields_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_media(monkeypatch)
    init.initialize(init.build_parser().parse_args(_story_args(tmp_path, story_tone="neon noir", sound_direction="pulsing synth", arc_style="serialized")))
    cfg = config.load_season_config(tmp_path, "acc", "s01")
    assert cfg.story_tone == "neon noir"
    assert cfg.sound_direction == "pulsing synth"
    assert cfg.arc_style == "serialized"


def test_story_init_stores_non_auto_episode_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # "tile the whole track" means nothing for a story season: its plan is
    # derived from the declared total and must not carry auto_episodes
    _fake_media(monkeypatch)
    init.initialize(init.build_parser().parse_args(_story_args(tmp_path)))
    cfg = config.load_season_config(tmp_path, "acc", "s01")
    assert cfg.mode == "story"
    assert cfg.auto_episodes is False


def test_audio_init_stores_zero_story_fields(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # a plain audio season must load cleanly with the story keys written as 0/""
    _fake_media(monkeypatch)
    song = tmp_path / "song.mp3"
    song.write_bytes(b"fake-song")
    (tmp_path / "char.png").write_bytes(b"fake-image")
    init.initialize(
        init.build_parser().parse_args(
            [
                "--project-root",
                str(tmp_path),
                "--account",
                "acc",
                "--season",
                "s01",
                "--audio",
                str(song),
                "--image",
                str(tmp_path / "char.png"),
                "--episodes",
                "3",
            ]
        )
    )
    cfg = config.load_season_config(tmp_path, "acc", "s01")
    assert cfg.mode == "audio"
    assert cfg.story_total_duration == 0.0
    assert cfg.arc_style == "episodic"


@pytest.mark.parametrize(
    "overrides, match",
    [
        ({"total_duration": "0"}, "total-duration"),
        ({"total_duration": "-5"}, "total-duration"),
        ({"total_duration": "3000"}, "> 99"),  # 3000/15 = 200 episodes
    ],
)
def test_story_init_rejects_bad_totals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overrides: dict, match: str):
    _fake_media(monkeypatch)
    with pytest.raises(ConfigError, match=match):
        init.initialize(init.build_parser().parse_args(_story_args(tmp_path, **overrides)))


def test_story_init_rejects_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_media(monkeypatch)
    argv = _story_args(tmp_path)
    argv += ["--audio", str(tmp_path / "song.mp3")]
    (tmp_path / "song.mp3").write_bytes(b"x")
    with pytest.raises(ConfigError, match="no --audio"):
        init.initialize(init.build_parser().parse_args(argv))


def test_re_init_retiles_story_season(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_media(monkeypatch)
    # a fresh season always counts as work
    assert init.initialize(init.build_parser().parse_args(_story_args(tmp_path, episode_duration="20"))) == 0
    plan = config.season_dirs(tmp_path, "acc", "s01")["analysis"] / "episodes.json"
    before = json.loads(plan.read_text())
    assert len(before["episodes"]) == 5  # ceil(100 / 20)
    # re-init without force re-tiles deterministically (no "already exists"
    # error); with an unchanged plan every file is byte-identical, so the run
    # reports EXIT_REUSED (nothing generated)
    assert init.re_init(tmp_path, "acc", "s01", force=False) == config.EXIT_REUSED
    after = json.loads(plan.read_text())
    assert after == before
    # a re-init that DOES change the plan (new episode duration) is work again
    argv = [*_story_args(tmp_path, episode_duration="25"), "--force"]
    assert init.initialize(init.build_parser().parse_args(argv)) == 0
    assert len(json.loads(plan.read_text())["episodes"]) == 4  # ceil(100 / 25)
    assert init.re_init(tmp_path, "acc", "s01", force=False) == config.EXIT_REUSED


def test_config_validation_rejects_bad_story_fields() -> None:
    from app.config import _validate_season_fields

    _validate_season_fields(Path("x"), {"mode": "story", "story_total_duration": 100.0, "episode_duration": 15.0})
    with pytest.raises(ConfigError, match="mode"):
        _validate_season_fields(Path("x"), {"mode": "video"})
    with pytest.raises(ConfigError, match="arc_style"):
        _validate_season_fields(Path("x"), {"arc_style": "linear"})
    with pytest.raises(ConfigError, match="story_total_duration"):
        _validate_season_fields(Path("x"), {"story_total_duration": "100"})
    with pytest.raises(ConfigError, match="story_total_duration"):
        _validate_season_fields(Path("x"), {"mode": "story", "story_total_duration": 0})
    # a story season missing the total key entirely can never tile its plan
    with pytest.raises(ConfigError, match="story_total_duration"):
        _validate_season_fields(Path("x"), {"mode": "story"})
    # episode_count must agree with ceil(total / episode_duration)
    with pytest.raises(ConfigError, match="episode_count"):
        _validate_season_fields(Path("x"), {"episode_count": 5, "story_total_duration": 100.0, "episode_duration": 15.0})


def test_story_season_config_reads_back(tmp_path: Path) -> None:
    base = tmp_path / "acc" / "s01"
    base.mkdir(parents=True)
    (base / "config.json").write_text(
        json.dumps(
            {
                "version": 1,
                "mode": "story",
                "story_total_duration": 120.0,
                "episode_duration": 15.0,
                "episode_count": 8,
                "story_tone": "cozy",
                "arc_style": "serialized",
            }
        ),
        encoding="utf-8",
    )
    cfg = config.load_season_config(tmp_path, "acc", "s01")
    assert cfg.mode == "story"
    assert cfg.episode_count == 8
    assert cfg.story_tone == "cozy"
    assert cfg.arc_style == "serialized"


def test_request_kwargs_generate_audio_by_mode() -> None:
    from app.video import request_kwargs

    audio_cfg = config.SeasonConfig(mode="audio", aspect_ratio="9:16")
    story_cfg = config.SeasonConfig(mode="story", aspect_ratio="9:16")
    assert request_kwargs(audio_cfg, 15, "1080p")["generate_audio"] is False
    # story seasons keep the provider-generated audio (no 7b re-mux)
    assert request_kwargs(story_cfg, 15, "1080p")["generate_audio"] is True


def test_story_directive_and_sound_note() -> None:
    from app.prompts import sound_direction_note, story_directive

    audio_cfg = config.SeasonConfig(mode="audio", story_tone="neon", sound_direction="synth", arc_style="serialized")
    assert not story_directive(audio_cfg)
    assert sound_direction_note(audio_cfg) == ""

    story_cfg = config.SeasonConfig(mode="story", story_tone="neon noir", arc_style="serialized")
    lines = story_directive(story_cfg)
    assert any("NO input song" in line for line in lines)
    assert any("neon noir" in line for line in lines)
    assert any("hook" in line for line in lines)  # serialized scaffolding
    episodic = config.SeasonConfig(mode="story", arc_style="episodic")
    assert any("self-contained" in line for line in story_directive(episodic))

    assert "pulsing synth" in sound_direction_note(config.SeasonConfig(mode="story", sound_direction="pulsing synth"))


def test_finalize_story_keeps_provider_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import finalize
    from app import video as video_tools

    dirs = config.season_dirs(tmp_path, "acc", "s01")
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    cfg = config.SeasonConfig(account="acc", season="s01", mode="story", episode_duration=15.0)
    entry = video_tools.EpisodeEntry(id="e01", status="completed", file="s01-e01.mp4", compress="pending")
    raw = dirs["video"].parent / "video" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "s01-e01.mp4").write_bytes(b"render")
    # the delivered file already carries the configured codec: the story
    # branch delivers the raw as-is and short-circuits as done, never muxing
    monkeypatch.setattr(video_tools, "is_final", lambda path: True)
    finalize.finalize_episode(cfg, dirs, entry, "e01", [], no_compress=False)
    assert entry.file == "s01-e01.mp4"
    assert entry.compress == "done"
    assert (dirs["video"] / "s01-e01.mp4").is_file()
    assert not (raw / "s01-e01.mp4").exists()


def test_finalize_story_no_compress_skips(tmp_path: Path) -> None:
    from app import finalize
    from app import video as video_tools

    dirs = config.season_dirs(tmp_path, "acc", "s01")
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    raw_dir = dirs["video"] / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    cfg = config.SeasonConfig(account="acc", season="s01", mode="story")
    entry = video_tools.EpisodeEntry(id="e01", status="completed", file="s01-e01.mp4", compress="pending")
    (raw_dir / "s01-e01.mp4").write_bytes(b"render")
    finalize.finalize_episode(cfg, dirs, entry, "e01", [], no_compress=True)
    assert entry.compress == "skipped"
    assert (dirs["video"] / "s01-e01.mp4").is_file()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "config.json").write_text(json.dumps({"version": 1, "llm": {}}), encoding="utf-8")
    (tmp_path / "acc").mkdir()
    (tmp_path / "acc" / "config.json").write_text(json.dumps({"version": 1, "account": "acc"}), encoding="utf-8")
    dirs = config.season_dirs(tmp_path, "acc", "s01")
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    (dirs["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    return tmp_path


@pytest.fixture()
def client(project: Path):
    from app.server import create_app
    from fastapi.testclient import TestClient

    return TestClient(create_app(project))


def test_init_endpoint_story_mode(client, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    monkeypatch.setattr("app.init.main", fake_main)
    body = {
        "season": "s09",
        "image": "acc/s09/image/char.png",
        "mode": "story",
        "total_duration": 120.0,
        "episode_duration": 15.0,
        "story_tone": "neon noir",
        "sound_direction": "pulsing synth",
        "arc_style": "serialized",
    }
    response = client.post("/api/v1/projects/acc/init", json=body)
    assert response.status_code == 200
    argv = captured[0]
    assert "--mode" in argv and argv[argv.index("--mode") + 1] == "story"
    assert "--total-duration" in argv and argv[argv.index("--total-duration") + 1] == "120.0"
    assert "--sound-direction" in argv and argv[argv.index("--sound-direction") + 1] == "pulsing synth"
    assert "--arc-style" in argv and argv[argv.index("--arc-style") + 1] == "serialized"
    # story init needs a duration: 0 fails before any workflow runs
    missing = client.post("/api/v1/projects/acc/init", json={**body, "total_duration": 0})
    assert missing.status_code == 400


def test_season_status_story_fields(project: Path, client) -> None:
    dirs = config.season_dirs(project, "acc", "s03")
    dirs["base"].mkdir(parents=True)
    dirs["analysis"].mkdir(parents=True)
    (dirs["base"] / "config.json").write_text(
        json.dumps(
            {
                "version": 1,
                "mode": "story",
                "story_total_duration": 90.0,
                "episode_duration": 15.0,
                "episode_count": 6,
            }
        ),
        encoding="utf-8",
    )
    (dirs["analysis"] / "episodes.json").write_text(
        json.dumps({"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15}]}),
        encoding="utf-8",
    )
    data = client.get("/api/v1/projects/acc/seasons/s03/status").json()
    assert data["mode"] == "story"
    assert data["story_total_duration"] == 90.0
    assert data["episode_duration"] == 15.0
