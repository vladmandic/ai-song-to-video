"""Unit tests for app/server.py + app/api_models.py (docs/PLAN-5.md step 8).

No ffmpeg/LLM/network: workflow functions are monkeypatched.
"""

# fixtures shadow module names, signature-mirroring fakes ignore params, ruff/
# pylint disagree on which section the app package lives in, and one test class
# legitimately carries many per-endpoint helpers
# pylint: disable=redefined-outer-name,unused-argument,wrong-import-order,too-many-public-methods

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from app import config, server
from app.api_models import RunRequest
from app.server import RunRegistry, create_app
from fastapi.testclient import TestClient


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "config.json").write_text(json.dumps({"version": 1, "llm": {}}), encoding="utf-8")
    (tmp_path / "acc").mkdir()
    (tmp_path / "acc" / "config.json").write_text(json.dumps({"version": 1, "account": "acc"}), encoding="utf-8")
    dirs = config.season_dirs(tmp_path, "acc", "s01")
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    (dirs["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (dirs["analysis"] / "episodes.json").write_text(
        json.dumps({"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15, "file": "e01-x.mp3"}]}),
        encoding="utf-8",
    )
    (dirs["prompt"] / "s01-e01.txt").write_text("prompt body", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def client(project: Path) -> TestClient:
    return TestClient(create_app(project))


def test_projects_report_character_tint(project: Path, client: TestClient):
    # no character image yet: tint is the empty string, not a crash
    plain = client.get("/api/v1/projects").json()
    assert plain[0]["tint"] == ""
    # a red character image yields the hue-preserved, saturation-maxed red
    from PIL import Image

    dirs = config.season_dirs(project, "acc", "s01")
    Image.new("RGB", (8, 8), (200, 30, 30)).save(dirs["image"] / "char-test.png")
    tinted = client.get("/api/v1/projects").json()
    assert tinted[0]["tint"] == "#e60000"


def test_list_characters(project: Path, client: TestClient):
    import os

    dirs = config.season_dirs(project, "acc", "s01")
    (dirs["image"] / "char-a.png").write_bytes(b"a")
    (dirs["image"] / "char-b.png").write_bytes(b"b")
    (dirs["image"] / "style.png").write_bytes(b"s")  # not a character
    # the season analysis names the character: both artworks resolve to it,
    # so they collapse to the newest one under that name
    dirs["image_analysis"].mkdir(parents=True, exist_ok=True)
    (dirs["image_analysis"] / "character.json").write_text(json.dumps({"name": "Ann"}), encoding="utf-8")
    for name, when in (
        ("char-a.png", 1_700_000_000),
        ("char-b.png", 1_700_000_100),
        ("style.png", 1_700_000_200),  # newest overall, but still filtered out
    ):
        os.utime(dirs["image"] / name, (when, when))
    # a second account contributes its own character; hidden accounts excluded
    # (characters live in season dirs, so each account needs one)
    other = project / "zed" / "s01"
    (other / "image").mkdir(parents=True)
    (other / "config.json").write_text(json.dumps({"version": 1, "character_name": "Zed"}), encoding="utf-8")
    (project / "zed" / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (other / "image" / "char-z.png").write_bytes(b"z")
    os.utime(other / "image" / "char-z.png", (1_700_000_300, 1_700_000_300))
    hidden = project / "_secret" / "s01"
    (hidden / "image").mkdir(parents=True)
    (hidden / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (project / "_secret" / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (hidden / "image" / "char-h.png").write_bytes(b"h")

    listed = client.get("/api/v1/characters").json()
    assert listed == [
        {"name": "Zed", "account": "zed", "image": "zed/s01/image/char-z.png"},
        {"name": "Ann", "account": "acc", "image": "acc/s01/image/char-b.png"},
    ]  # season character_name wins, else the analysis name; same (account, name)
    # collapses to the newest artwork (char-b is newer than char-a)
    shown = TestClient(create_app(project, show_hidden=True)).get("/api/v1/characters").json()
    assert any(item["account"] == "_secret" for item in shown)  # show_hidden includes it


def test_list_characters_dedupes_by_name(project: Path, client: TestClient):
    import os

    first = config.season_dirs(project, "acc", "s01")
    second = config.season_dirs(project, "acc", "s02")
    second["image"].mkdir(parents=True)
    (second["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (first["image"] / "char-buddy.png").write_bytes(b"old")
    (second["image"] / "char-buddy.png").write_bytes(b"new")
    os.utime(first["image"] / "char-buddy.png", (1_700_000_000, 1_700_000_000))
    os.utime(second["image"] / "char-buddy.png", (1_700_000_100, 1_700_000_100))

    listed = client.get("/api/v1/characters").json()
    assert listed == [{"name": "buddy", "account": "acc", "image": "acc/s02/image/char-buddy.png"}]


class TestRunRegistry:
    def test_state_transitions_and_persistence(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        run = registry.create("caption", "acc", "s01")
        assert run.status == "queued"
        registry.update(run.id, "running")
        registry.update(run.id, "succeeded")
        assert run.finished_at
        # reload: finished runs keep their status
        reloaded = RunRegistry(tmp_path)
        assert reloaded.runs[run.id].status == "succeeded"

    def test_snapshot_carries_reported_progress(self, tmp_path: Path):
        from app import progress

        registry = RunRegistry(tmp_path)
        run = registry.create("prompts", "acc", "s01")
        registry.update(run.id, "running")
        thread = threading.Thread(target=progress.report, args=(3, 7, "e02 summary"), name=f"run-{run.id}")
        thread.start()
        thread.join()
        snapshot = next(r for r in registry.snapshot() if r.id == run.id)
        assert snapshot.progress is not None
        assert (snapshot.progress.done, snapshot.progress.total) == (3, 7)
        assert snapshot.progress.label == "e02 summary"
        # an intra-step detail (tela serve job percentage) rides along, tagged
        # with the episode it belongs to
        detail = threading.Thread(target=progress.set_detail, args=(0.42, "e02"), name=f"run-{run.id}")
        detail.start()
        detail.join()
        snapshot = next(r for r in registry.snapshot() if r.id == run.id)
        assert snapshot.progress is not None
        assert snapshot.progress.detail == 0.42
        assert snapshot.progress.step == "e02"
        # a finished run shows its outcome, not its step count
        registry.update(run.id, "succeeded")
        snapshot = next(r for r in registry.snapshot() if r.id == run.id)
        assert snapshot.progress is None

    def test_with_progress_survives_on_the_original(self, tmp_path: Path):
        # the registry record stays clean; only copies carry the progress
        # field, so runs.json and terminal frames keep the wire shape
        from app import progress

        registry = RunRegistry(tmp_path)
        run = registry.create("video", "acc", "s01")
        registry.update(run.id, "running")
        thread = threading.Thread(target=progress.report, args=(1, 4, "e01 done"), name=f"run-{run.id}")
        thread.start()
        thread.join()
        copy = registry.with_progress(run)
        assert copy.progress is not None
        assert run.progress is None
        # list_for carries it too
        listed = next(r for r in registry.list_for("acc") if r.id == run.id)
        assert listed.progress is not None

    def test_in_flight_marked_lost_on_load(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        registry.create("video", "acc", "s01")
        reloaded = RunRegistry(tmp_path)
        run = next(iter(reloaded.runs.values()))
        assert run.status == "lost"
        assert "restarted" in run.error

    def test_list_for_filters(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        registry.create("caption", "acc", "s01")
        registry.create("video", "acc", "s02")
        assert len(registry.list_for("acc")) == 2
        assert len(registry.list_for("acc", "s02")) == 1

    def test_lost_run_survives_the_worker_unwind(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        run = registry.create("caption", "acc", "s01")
        registry.update(run.id, "running")
        assert registry.abort_all() == 1
        assert registry.runs[run.id].status == "lost"
        # the unwinding worker reports its (meaningless) late outcomes: they
        # must not overwrite the "lost" status a re-trigger resumes from
        registry.update(run.id, "failed", "cancelled by user")
        registry.update(run.id, "succeeded")
        assert registry.runs[run.id].status == "lost"
        assert "server shut down" in registry.runs[run.id].error

    def test_malformed_run_records_dropped_on_load(self, tmp_path: Path):
        (tmp_path / "runs.json").write_text(
            json.dumps(
                {
                    "runs": [
                        {
                            "id": "ok1",
                            "workflow": "video",
                            "account": "a",
                            "season": "s01",
                            "status": "succeeded",
                            "started_at": "t",
                            "finished_at": "t",
                            "error": "",
                        },
                        {"id": "bad", "workflow": 42},
                        7,
                    ]
                }
            ),
            encoding="utf-8",
        )
        registry = RunRegistry(tmp_path)
        assert list(registry.runs) == ["ok1"]


class TestEndpoints:
    def test_health(self, client: TestClient):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_settings_round_trip(self, project: Path, client: TestClient):
        # defaults reflect stored state (the fixture has an empty llm block)
        response = client.get("/api/v1/settings")
        assert response.status_code == 200
        assert response.json()["model"] == config.DEFAULT_LLM_MODEL
        assert response.json()["api_key"] == ""
        assert response.json()["codec"] == config.DEFAULT_CODEC_NAME
        assert response.json()["codec_hw"] is config.DEFAULT_CODEC_HW
        assert response.json()["codec_quality"] == config.DEFAULT_CODEC_QUALITY
        # a pre-redesign codecs block (encoder/crf) reads as the defaults
        (project / "config.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "llm": {},
                    "codecs": {"encoder": "av1_nvenc", "crf": 35},
                }
            ),
            encoding="utf-8",
        )
        legacy = client.get("/api/v1/settings").json()
        assert legacy["codec"] == config.DEFAULT_CODEC_NAME
        assert legacy["codec_quality"] == config.DEFAULT_CODEC_QUALITY
        # put persists llm key fallback + codec block and get reads them back
        response = client.put(
            "/api/v1/settings",
            json={
                "model": "m1",
                "base_url": "http://localhost:9999",
                "api_key": "stored-key",
                "device": "cpu",
                "ffmpeg_path": "/usr/bin/ffmpeg",
                "codec": "x265",
                "codec_hw": False,
                "codec_quality": 8,
            },
        )
        assert response.status_code == 200
        body = client.get("/api/v1/settings").json()
        assert body["model"] == "m1"
        assert body["api_key"] == "stored-key"
        assert body["device"] == "cpu"
        assert body["codec"] == "x265"
        assert body["codec_hw"] is False
        assert body["codec_quality"] == 8
        saved = json.loads((project / "config.json").read_text(encoding="utf-8"))
        assert saved["llm"]["api_key_fallback"] == "stored-key"
        assert saved["device"] == "cpu"
        assert "asr_device" not in saved  # legacy key migrated on save
        assert saved["codecs"] == {"codec": "x265", "hw": False, "quality": 8}

    def test_settings_legacy_asr_device_key(self, project: Path, client: TestClient):
        # pre-rename configs store the device under asr_device; the settings
        # endpoint keeps resolving it until the next save migrates the key
        (project / "config.json").write_text(
            json.dumps({"version": 1, "llm": {}, "asr_device": "cuda"}),
            encoding="utf-8",
        )
        assert client.get("/api/v1/settings").json()["device"] == "cuda"

    def test_settings_rejects_bad_codec_values(self, client: TestClient):
        base = {"model": "m", "base_url": "http://localhost:8080"}
        for patch in (
            {"codec": "x266"},
            {"codec_quality": 11},
            {"codec_quality": -1},
            {"codec_quality": "eight"},
        ):
            response = client.put("/api/v1/settings", json={**base, **patch})
            assert response.status_code == 422, patch

    def test_settings_partial_put_keeps_the_other_fields(self, client: TestClient):
        client.put(
            "/api/v1/settings",
            json={
                "model": "m1",
                "base_url": "http://localhost:8080",
                "api_key": "stored",
                "device": "cpu",
                "ffmpeg_path": "/stored/ffmpeg",
                "codec": "x265",
                "codec_hw": True,
                "codec_quality": 7,
            },
        )
        response = client.put("/api/v1/settings", json={"model": "m2"})
        assert response.status_code == 200
        body = client.get("/api/v1/settings").json()
        assert body["model"] == "m2"
        assert body["api_key"] == "stored"
        assert body["device"] == "cpu"
        assert body["ffmpeg_path"] == "/stored/ffmpeg"
        assert body["codec"] == "x265"
        assert body["codec_quality"] == 7

    def test_settings_test_uses_the_drafted_values(self, client: TestClient, monkeypatch):
        """/settings/test reports on the rendered form, not on the stored config.

        /health answers for the STORED llm block, so "test connection" after
        typing a new endpoint would otherwise report on the previous one.
        """
        from app import llm as llm_tools

        for name in ("SOCIALS_LLM_BASE_URL", "SOCIALS_LLM_MODEL"):
            monkeypatch.delenv(name, raising=False)
        client.put("/api/v1/settings", json={"model": "stored-model", "base_url": "http://stored:8080"})
        seen: list[llm_tools.LlmConfig] = []

        def fake_ping(llm: llm_tools.LlmConfig, timeout_s: float = 5.0) -> bool:
            seen.append(llm)
            return True

        monkeypatch.setattr(llm_tools, "ping", fake_ping)

        response = client.post("/api/v1/settings/test", json={"model": "drafted-model", "base_url": "http://drafted:1234"})
        assert response.status_code == 200
        assert response.json()["llm_reachable"] is True
        assert seen[-1].model == "drafted-model"
        assert seen[-1].base_url == "http://drafted:1234"
        # the stored config is left alone: testing is not a save
        assert client.get("/api/v1/settings").json()["model"] == "stored-model"

        # an omitted field keeps its stored value
        client.post("/api/v1/settings/test", json={"base_url": "http://drafted:1234"})
        assert seen[-1].model == "stored-model"
        assert seen[-1].base_url == "http://drafted:1234"

    def test_settings_env_wins_over_stored_ffmpeg_path(self, project: Path, client: TestClient, monkeypatch):
        from app import ffmpeg as ffmpeg_tools

        monkeypatch.setenv("SOCIALS_FFMPEG_PATH", "/env/ffmpeg")
        response = client.put("/api/v1/settings", json={"ffmpeg_path": "/stored/ffmpeg"})
        assert response.status_code == 200
        # the live tool path honours the env override, the disk keeps the stored one
        assert ffmpeg_tools._TOOL_OVERRIDE == "/env/ffmpeg"  # pylint: disable=protected-access
        saved = json.loads((project / "config.json").read_text(encoding="utf-8"))
        assert saved["ffmpeg_path"] == "/stored/ffmpeg"

    def test_settings_corrupt_stored_quality_degrades(self, project: Path, client: TestClient):
        (project / "config.json").write_text(
            json.dumps({"version": 1, "llm": {}, "codecs": {"quality": "eight"}}),
            encoding="utf-8",
        )
        body = client.get("/api/v1/settings").json()
        assert body["codec_quality"] == config.DEFAULT_CODEC_QUALITY

    def test_season_config_partial_put_keeps_omitted_fields(self, project: Path, client: TestClient):
        path = project / "acc" / "s01" / "config.json"
        path.write_text(
            json.dumps({"version": 1, "prompt_hints": "keep me", "text_share_max": 90}),
            encoding="utf-8",
        )
        response = client.put(
            "/api/v1/projects/acc/seasons/s01/config",
            json={"provider": "pixverse", "provider_model": "v7", "resolution": "1080p", "aspect_ratio": "9:16"},
        )
        assert response.status_code == 200
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["prompt_hints"] == "keep me"  # omitted fields survive the PUT
        assert saved["text_share_max"] == 90
        assert saved["provider"] == "pixverse"

    def test_season_config_partial_put_validates_the_merged_view(self, project: Path, client: TestClient):
        # a one-sided edit that breaks a cross-field constraint against a STORED
        # value must 400, not brick every later load_season_config
        path = project / "acc" / "s01" / "config.json"
        path.write_text(
            json.dumps({"version": 1, "text_share_min": 80}),
            encoding="utf-8",
        )
        response = client.put("/api/v1/projects/acc/seasons/s01/config", json={"text_share_max": 50})
        assert response.status_code == 400  # 50 < stored text_share_min 80
        assert json.loads(path.read_text(encoding="utf-8")) == {"version": 1, "text_share_min": 80}
        response = client.put("/api/v1/projects/acc/seasons/s01/config", json={"text_share_max": 90})
        assert response.status_code == 200
        assert json.loads(path.read_text(encoding="utf-8"))["text_share_max"] == 90

    def test_defaults_round_trip(self, project: Path, client: TestClient):
        body = client.get("/api/v1/defaults").json()
        assert body["provider"] == config.DEFAULT_PROVIDER  # hardcoded baseline
        assert not (project / "defaults.json").exists()  # GET must not create it
        response = client.put("/api/v1/defaults", json={"provider": "vidlab", "cuts_min": 3})
        assert response.status_code == 200
        saved = json.loads((project / "defaults.json").read_text(encoding="utf-8"))
        assert saved == {"provider": "vidlab", "cuts_min": 3}
        body = client.get("/api/v1/defaults").json()
        assert body["provider"] == "vidlab"
        assert body["cuts_min"] == 3
        assert body["cuts_max"] == config.DEFAULT_CUTS_RANGE[1]  # untouched key
        # a later partial PUT keeps the earlier stored defaults
        client.put("/api/v1/defaults", json={"provider_model": "k2"})
        body = client.get("/api/v1/defaults").json()
        assert body["provider"] == "vidlab"
        assert body["provider_model"] == "k2"

    def test_defaults_reject_invalid_values(self, client: TestClient):
        # a cross-field break (min > max) against the effective defaults 400s
        response = client.put("/api/v1/defaults", json={"cuts_min": 9, "cuts_max": 1})
        assert response.status_code == 400
        # an out-of-range value fails pydantic validation before the handler
        response = client.put("/api/v1/defaults", json={"dlss_vsr_scale": 9.0})
        assert response.status_code == 422

    def test_defaults_fill_season_keys_the_config_omits(self, project: Path, client: TestClient):
        path = project / "acc" / "s01" / "config.json"
        path.write_text(json.dumps({"version": 1}), encoding="utf-8")
        client.put("/api/v1/defaults", json={"provider_model": "custom", "watermark_opacity": 0.9})
        cfg = config.load_season_config(project, "acc", "s01")
        assert cfg.provider_model == "custom"
        assert cfg.watermark_opacity == 0.9
        # the season's own value always wins over defaults.json
        data = json.loads(path.read_text(encoding="utf-8"))
        data["watermark_opacity"] = 0.2
        path.write_text(json.dumps(data), encoding="utf-8")
        cfg = config.load_season_config(project, "acc", "s01")
        assert cfg.watermark_opacity == 0.2

    def test_season_status(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        data = response.json()
        assert data["analysis_exists"] is True
        assert data["madmom_exists"] is False  # fixture has no madmom.json
        assert data["episodes"][0]["id"] == "e01"
        assert data["episodes"][0]["prompt_exists"] is True
        assert data["prompts_exist"] is True

    def test_season_status_corrupt_json_degrades(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["analysis"] / "episodes.json").write_text("{{ not json", encoding="utf-8")
        dirs["video"].joinpath("manifest.json").write_text("[1, 2]", encoding="utf-8")
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        assert response.json()["episodes"] == []

    def test_season_status_bad_start_degrades(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["analysis"] / "episodes.json").write_text(
            json.dumps({"version": 1, "episodes": [{"id": "e01", "start": "x", "end": 15}]}),
            encoding="utf-8",
        )
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        assert response.json()["episodes"][0]["start"] == 0.0

    def test_auth_middleware_only_guards_api(self, project: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("SOCIALS_API_KEY", "secret")
        client = TestClient(create_app(project))
        assert client.get("/api/v1/health").status_code == 200  # exempt
        assert client.get("/api/v1/projects").status_code == 401  # guarded
        assert client.get("/api/v1/projects", headers={"authorization": "Bearer secret"}).status_code == 200
        assert client.get("/").status_code != 401  # SPA is never blocked

    def test_underscore_accounts_hidden_unless_all(self, project: Path):
        hidden = project / "_perfect"
        hidden.mkdir()
        (hidden / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        visible = TestClient(create_app(project)).get("/api/v1/projects").json()
        assert [p["account"] for p in visible] == ["acc"]
        shown = TestClient(create_app(project, show_hidden=True)).get("/api/v1/projects").json()
        assert [p["account"] for p in shown] == ["_perfect", "acc"]
        # the topbar filter toggle overrides the startup default in BOTH
        # directions: ?show_all=true reveals, ?show_all=false hides
        forced = TestClient(create_app(project)).get("/api/v1/projects?show_all=true").json()
        assert [p["account"] for p in forced] == ["_perfect", "acc"]
        suppressed = TestClient(create_app(project, show_hidden=True)).get("/api/v1/projects?show_all=false").json()
        assert [p["account"] for p in suppressed] == ["acc"]
        # health reports the startup default so the toggle's initial pressed
        # state follows `--all`
        assert TestClient(create_app(project)).get("/api/v1/health").json()["show_hidden"] is False
        assert TestClient(create_app(project, show_hidden=True)).get("/api/v1/health").json()["show_hidden"] is True
        # the same override applies to the character listing and the dashboard
        characters = TestClient(create_app(project)).get("/api/v1/characters?show_all=true").json()
        assert all(item["account"] != "_perfect" for item in characters)  # no char images there: empty either way
        dashboard = TestClient(create_app(project)).get("/api/v1/dashboard?show_all=true").json()
        assert {row["account"] for row in dashboard} == {"acc", "_perfect"}

    def test_projects_sorted_newest_first(self, project: Path, client: TestClient):
        # recency = newest mtime among the season folders' entries (the first
        # two levels of the account directory), NOT the alphabetical order and
        # NOT deeper: a folder below the season's own entries must not reorder
        # the card on its own
        import os

        other = project / "zed"
        season = other / "s01"
        (season / "video").mkdir(parents=True)
        (other / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        # "zed" sorts after "acc" alphabetically but an entry INSIDE its season
        # folder is far in the future, so it must come first
        future = 2_000_000_000
        os.utime(season / "video", (future, future))
        # folders one level below the season's entries (third level) do NOT
        # count: even fresher than zed's, they must not lift acc above it
        deep = project / "acc" / "s01" / "nested" / "deeper"
        deep.mkdir(parents=True)
        os.utime(deep, (future + 500, future + 500))
        assert [p["account"] for p in client.get("/api/v1/projects").json()] == ["zed", "acc"]

    def test_reveal_project_opens_the_dir(self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        # the desktop opener is a detached subprocess: record the command
        # instead of spawning a file manager inside the test run
        commands: list[list[str]] = []
        monkeypatch.setattr(
            server,
            "_open_in_file_manager",
            lambda path: commands.append([str(path)]),
        )
        response = client.post("/api/v1/projects/acc/reveal")
        assert response.status_code == 200
        assert commands == [[str(project / "acc")]]
        missing = client.post("/api/v1/projects/nope/reveal")
        assert missing.status_code == 404

    def test_list_seasons(self, project: Path, client: TestClient):
        # s01 delivered a final video: the home grid marks its season chip
        video_dir = config.season_dirs(project, "acc", "s01")["video"]
        (video_dir / "acc-s01-full.mp4").write_bytes(b"")
        response = client.get("/api/v1/projects/acc/seasons")
        assert response.status_code == 200
        assert response.json() == [{"id": "s01", "mode": "audio", "has_final_video": True}]
        missing = client.get("/api/v1/projects/nope/seasons")
        assert missing.status_code == 404

    def test_list_seasons_reports_story_mode(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s02")
        dirs["base"].mkdir(parents=True)
        (dirs["base"] / "config.json").write_text(
            json.dumps({"version": 1, "mode": "story", "story_total_duration": 120.0, "episode_count": 8}),
            encoding="utf-8",
        )
        rows = client.get("/api/v1/projects/acc/seasons").json()
        assert rows == [
            {"id": "s01", "mode": "audio", "has_final_video": False},
            {"id": "s02", "mode": "story", "has_final_video": False},
        ]

    def test_character_image_pooled_across_seasons(self, project: Path, client: TestClient):
        import os

        first = config.season_dirs(project, "acc", "s01")["image"]
        second = config.season_dirs(project, "acc", "s02")
        second["base"].mkdir(parents=True)
        (second["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        old = first / "char-old.png"
        old.write_bytes(b"old")
        os.utime(old, (0, 0))  # strictly older than anything created below
        new = second["image"] / "char-new.png"
        new.parent.mkdir(parents=True)
        new.write_bytes(b"new")
        response = client.get("/api/v1/projects/acc/character")
        assert response.status_code == 200
        assert response.content == b"new"  # the newest image wins account-wide

    def test_unknown_season_404(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s09/status")
        assert response.status_code == 404

    def test_prompt_text(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/prompts/e01")
        assert response.status_code == 200
        assert response.text == "prompt body"

    def test_prompt_traversal(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/prompts/..%2F..%2Fconfig")
        assert response.status_code in (400, 404, 422)

    def test_path_escape_rejected(self):
        from app.server import _safe_child
        from fastapi import HTTPException

        base = Path("/tmp/base-x")
        base.mkdir(exist_ok=True)
        with pytest.raises(HTTPException):
            _safe_child(base, "..", "..", "etc", "passwd")


class TestRunTrigger:
    def test_run_completes(self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        seen: list[str] = []

        def fake_captions(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            seen.append(f"{account}/{season}:{force}")
            return 0

        monkeypatch.setattr(caption, "captions", fake_captions)
        response = client.post(
            "/api/v1/projects/acc/seasons/s01/runs",
            json={"workflow": "caption", "force": True},
        )
        assert response.status_code == 200
        run_id = response.json()["id"]
        final = _wait_run(client, run_id)
        assert final["status"] == "succeeded"
        assert seen == ["acc/s01:True"]

    def test_run_failure_surfaces(self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        def boom(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            msg = "deliberate failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(caption, "captions", boom)
        response = client.post("/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"})
        final = _wait_run(client, response.json()["id"])
        assert final["status"] == "failed"
        assert "deliberate failure" in final["error"]

    def test_registry_cancel_and_terminal_overwrite_guard(self, tmp_path: Path):
        from app import progress

        registry = RunRegistry(tmp_path)
        run = registry.create("caption", "acc", "s01")
        registry.update(run.id, "running")
        assert registry.cancel(run.id) is True
        assert run.status == "failed"
        assert run.error == "cancelled by user"
        assert progress.cancelled(run.id)
        # the unwinding worker reports finished/failed afterwards: the
        # cancellation reason must survive untouched
        registry.update(run.id, "failed", "exit code 0")
        assert run.error == "cancelled by user"
        # cancelling a finished run is a no-op
        assert registry.cancel(run.id) is False

    def test_cancel_endpoint(self, project: Path, monkeypatch: pytest.MonkeyPatch):
        from app import caption, progress

        # NOTE: context-managed client on purpose. A plain TestClient tears
        # down its anyio portal after EVERY request, and the teardown joins
        # the portal task group - a background run still blocked inside
        # asyncio.to_thread deadlocks the first request's response read.
        release = threading.Event()
        seen_cancelled: list[bool] = []

        def blocking(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            # like the real workflows: poll the cancellation token at
            # checkpoints instead of blocking on one long wait
            started = time.monotonic()
            while time.monotonic() - started < 5.0:
                if release.wait(0.05):
                    return 0
                if progress.cancelled(progress.current() or ""):
                    seen_cancelled.append(True)
                    raise progress.Aborted("cancelled")
            return 0

        monkeypatch.setattr(caption, "captions", blocking)
        with TestClient(create_app(project)) as client:
            response = client.post("/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"})
            run_id = response.json()["id"]
            # wait until the run thread is inside the workflow
            for _ in range(50):
                if client.get(f"/api/v1/runs/{run_id}").json()["status"] == "running":
                    break
                time.sleep(0.1)
            cancelled = client.post(f"/api/v1/runs/{run_id}/cancel")
            assert cancelled.status_code == 200
            data = cancelled.json()
            assert data["status"] == "failed"
            assert data["error"] == "cancelled by user"
            # the workflow noticed the token at its next checkpoint...
            deadline = time.monotonic() + 5.0
            while not seen_cancelled and time.monotonic() < deadline:
                time.sleep(0.05)
            assert seen_cancelled == [True]
            # ...and the cancellation reason is never overwritten by its outcome
            for _ in range(50):
                final = client.get(f"/api/v1/runs/{run_id}").json()
                if final["status"] == "failed" and final["error"] == "cancelled by user":
                    break
                time.sleep(0.1)
            assert final["status"] == "failed"
            assert final["error"] == "cancelled by user"
            release.set()

    def test_cancel_unknown_run_is_404(self, client: TestClient):
        assert client.post("/api/v1/runs/nosuch/cancel").status_code == 404

    def test_cancelled_run_never_starts(self, project: Path, monkeypatch: pytest.MonkeyPatch):
        from app import caption, progress

        ran: list[str] = []
        # gate keeps the worker queued at workflow entry until the cancel has
        # been recorded, so the pre-start guard in _run_workflow deterministically
        # wins the race; the deadline keeps a broken gate from hanging pytest
        gate = threading.Event()
        deadline = time.monotonic() + 5.0

        def fake_captions(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            while not gate.is_set() and time.monotonic() < deadline:
                time.sleep(0.02)
            ran.append(progress.current() or "?")
            return 0

        monkeypatch.setattr(caption, "captions", fake_captions)
        with TestClient(create_app(project)) as client:
            response = client.post("/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"})
            run_id = response.json()["id"]
            # wait until the worker is inside the gated workflow (queued/running)
            for _ in range(50):
                if client.get(f"/api/v1/runs/{run_id}").json()["status"] in (
                    "queued",
                    "running",
                ):
                    break
                time.sleep(0.05)
            cancelled = client.post(f"/api/v1/runs/{run_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "failed"
            assert cancelled.json()["error"] == "cancelled by user"
            gate.set()  # release the worker: it must abort before doing work
            final = _wait_run(client, run_id)
            assert final["status"] == "failed"
            assert final["error"] == "cancelled by user"
            assert progress.cancelled(run_id)
            # the gated worker wakes asynchronously: wait for it to record
            # its entry, then confirm it performed no captions work
            for _ in range(50):
                if ran:
                    break
                time.sleep(0.05)
            # progress.current() returns the bare run id (app/progress.py)
            assert ran == [run_id]


class TestPhase7Endpoints:
    def test_run_log_endpoints(self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption
        from app.logger import log

        def noisy(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            log.warning("hello from run %s", season)
            time.sleep(0.05)
            return 0

        monkeypatch.setattr(caption, "captions", noisy)
        response = client.post("/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"})
        final = _wait_run(client, response.json()["id"])
        assert final["status"] == "succeeded"
        assert final["log_exists"] is True
        log_res = client.get(f"/api/v1/runs/{final['id']}/log")
        assert log_res.status_code == 200
        data = log_res.json()
        assert "hello from run" in data["text"]
        assert data["truncated"] is False
        missing = client.get("/api/v1/runs/nosuch/log")
        assert missing.status_code == 404

    def test_dashboard_aggregates(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["video"] / "manifest.json").write_text(
            json.dumps({"entries": {"e01": {"status": "completed"}, "e02": {"status": "running"}}}),
            encoding="utf-8",
        )
        response = client.get("/api/v1/dashboard")
        assert response.status_code == 200
        rows = response.json()
        assert rows == [
            {
                "account": "acc",
                "seasons": 1,
                "episodes_total": 1,
                "videos_done": 1,
                "failed_runs": 0,
            }
        ]

    def test_delete_video_resets_manifest_entry(self, project: Path, client: TestClient):
        from app import dlss, watermark
        from app import video as video_tools

        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["video"] / "s01-e01.mp4").write_bytes(b"x")
        raw = dirs[video_tools.RAW_DIR]
        (raw / "s01-e01.mp4").write_bytes(b"x")
        # the render's backup + sidecar family must be cleaned up together
        (raw / f"s01-e01.mp4{dlss.PROVIDER_SUFFIX}").write_bytes(b"x")
        (raw / f"s01-e01.mp4{dlss.SIDECAR_SUFFIX}").write_bytes(b"{}")
        (raw / f"s01-e01.mp4{watermark.SIDECAR_SUFFIX}").write_bytes(b"{}")
        (raw / f"s01-e01.mp4{watermark.PREMARK_SUFFIX}").write_bytes(b"x")
        manifest = video_tools.Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.file = "s01-e01.mp4"
        entry.compress = "done"
        video_tools.save_manifest(dirs, manifest)

        response = client.delete("/api/v1/projects/acc/seasons/s01/videos/s01-e01.mp4")
        assert response.status_code == 200, response.text
        assert not (dirs["video"] / "s01-e01.mp4").exists()
        assert not (raw / "s01-e01.mp4").exists()
        for suffix in (
            dlss.PROVIDER_SUFFIX,
            dlss.SIDECAR_SUFFIX,
            watermark.SIDECAR_SUFFIX,
            watermark.PREMARK_SUFFIX,
        ):
            assert not (raw / f"s01-e01.mp4{suffix}").exists()
        # the manifest entry reset to ungenerated so a video run re-renders it
        saved = video_tools.load_manifest(dirs)
        line = saved.entries["e01"]
        assert line.status == "pending"
        assert line.file == ""
        assert line.compress == "pending"

    def test_delete_video_missing_is_404(self, project: Path, client: TestClient):
        response = client.delete("/api/v1/projects/acc/seasons/s01/videos/nope.mp4")
        assert response.status_code == 404

    def test_raw_render_is_listed_served_and_stated(self, project: Path, client: TestClient):
        """A generated-but-not-finalized render is playable as soon as it
        lands: listed by /videos, served by the videos endpoint, and the
        season status reports it with state "raw"."""
        from app import video as video_tools

        dirs = config.season_dirs(project, "acc", "s01")
        raw = dirs[video_tools.RAW_DIR]
        (raw / "s01-e01.mp4").write_bytes(b"render")
        manifest = video_tools.Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.file = "s01-e01.mp4"
        entry.compress = "pending"
        video_tools.save_manifest(dirs, manifest)

        listed = client.get("/api/v1/projects/acc/seasons/s01/videos")
        assert listed.status_code == 200
        assert listed.json() == [{"name": "s01-e01.mp4", "size": 6, "where": "raw", "modified": listed.json()[0]["modified"]}]
        served = client.get("/api/v1/projects/acc/seasons/s01/videos/s01-e01.mp4")
        assert served.status_code == 200
        assert served.content == b"render"
        status = client.get("/api/v1/projects/acc/seasons/s01/status").json()
        video = next(v for v in status["videos"] if v["name"] == "s01-e01.mp4")
        assert video["state"] == "raw"
        assert video["where"] == "raw"
        # the episode row exposes the same file through the manifest entry
        episode = next(ep for ep in status["episodes"] if ep["id"] == "e01")
        assert episode["video"]["file"] == "s01-e01.mp4"

    def test_delete_raw_only_video_removes_the_render(self, project: Path, client: TestClient):
        from app import video as video_tools

        dirs = config.season_dirs(project, "acc", "s01")
        raw = dirs[video_tools.RAW_DIR]
        (raw / "s01-e01.mp4").write_bytes(b"render")
        manifest = video_tools.Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.file = "s01-e01.mp4"
        video_tools.save_manifest(dirs, manifest)

        response = client.delete("/api/v1/projects/acc/seasons/s01/videos/s01-e01.mp4")
        assert response.status_code == 200, response.text
        assert not (raw / "s01-e01.mp4").exists()
        saved = video_tools.load_manifest(dirs)
        assert saved.entries["e01"].status == "pending"

    def test_export_include_analysis_keeps_json(self, project: Path, client: TestClient):
        import io
        import zipfile

        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["analysis"] / "episodes.json").write_text("{}", encoding="utf-8")
        (dirs["audio"] / "song.mp3").write_bytes(b"x" * 2048)

        # default: the whole audio tree (media included) stays out
        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            assert "audio/analysis/episodes.json" not in bundle.namelist()

        with_analysis = client.get("/api/v1/projects/acc/seasons/s01/export?include_analysis=true")
        with zipfile.ZipFile(io.BytesIO(with_analysis.content)) as bundle:
            names = bundle.namelist()
        assert "audio/analysis/episodes.json" in names
        # the audio media outside the analysis subtree still stays pruned
        assert "audio/song.mp3" not in names

    def test_delete_prompt_removes_caption_and_sha(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["prompt"] / "s01-e01.txt").write_text("prompt", encoding="utf-8")
        (dirs["prompt"] / "s01-e01.caption.txt").write_text("cap", encoding="utf-8")
        (dirs["prompt"] / "s01-e01.caption.sha").write_text("abc\n", encoding="utf-8")

        response = client.delete("/api/v1/projects/acc/seasons/s01/prompts/e01")
        assert response.status_code == 200, response.text
        assert not (dirs["prompt"] / "s01-e01.txt").exists()
        assert not (dirs["prompt"] / "s01-e01.caption.txt").exists()
        assert not (dirs["prompt"] / "s01-e01.caption.sha").exists()

    def test_delete_prompt_missing_is_404(self, project: Path, client: TestClient):
        response = client.delete("/api/v1/projects/acc/seasons/s01/prompts/e09")
        assert response.status_code == 404
        # a caption without a prompt still counts as an artifact to remove
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["prompt"] / "s01-e02.caption.txt").write_text("cap", encoding="utf-8")
        again = client.delete("/api/v1/projects/acc/seasons/s01/prompts/e02")
        assert again.status_code == 200
        assert not (dirs["prompt"] / "s01-e02.caption.txt").exists()

    def test_copy_season(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["prompt"] / "s01-e01.caption.txt").write_text("cap", encoding="utf-8")
        response = client.post("/api/v1/projects/acc/seasons/s01/copy", json={"target": "s02"})
        assert response.status_code == 200, response.text
        dst = config.season_dirs(project, "acc", "s02")
        assert (dst["prompt"] / "s02-e01.txt").is_file()
        assert (dst["prompt"] / "s02-e01.caption.txt").is_file()
        assert not (dst["prompt"] / "s01-e01.txt").exists()
        # conflict when the target already exists
        again = client.post("/api/v1/projects/acc/seasons/s01/copy", json={"target": "s02"})
        assert again.status_code == 409
        missing = client.post("/api/v1/projects/acc/seasons/s09/copy", json={"target": "s03"})
        assert missing.status_code == 404

    def test_export_zip(self, project: Path, client: TestClient):
        import io
        import zipfile

        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            names = bundle.namelist()
        assert "prompt/s01-e01.txt" in names
        empty = client.get("/api/v1/projects/acc/seasons/s01/export?include_manifest=true&include_analysis=false")
        # non-empty bundle because the base dir always has files
        assert empty.status_code == 200

    def test_export_always_includes_config(self, project: Path, client: TestClient):
        # config.json lives in the season base, so every season exports non-empty
        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        assert response.status_code == 200

    def test_export_excludes_media_roots(self, project: Path, client: TestClient):
        import io
        import zipfile

        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["video"]).mkdir(exist_ok=True)
        (dirs["video"] / "s01-e01.mp4").write_bytes(b"x" * 2048)
        (dirs["video"] / "manifest.json").write_text(json.dumps({"version": 1, "entries": {}}), encoding="utf-8")
        (dirs["audio"] / "song.mp3").write_bytes(b"x" * 2048)

        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            names = bundle.namelist()
        # media trees stay out of the default text bundle
        assert "video/s01-e01.mp4" not in names
        assert "video/manifest.json" not in names
        assert "prompt/s01-e01.txt" in names

        with_manifest = client.get("/api/v1/projects/acc/seasons/s01/export?include_manifest=true")
        with zipfile.ZipFile(io.BytesIO(with_manifest.content)) as bundle:
            names = bundle.namelist()
        assert "video/manifest.json" in names
        assert "video/s01-e01.mp4" not in names


def _wait_run(client: TestClient, run_id: str, attempts: int = 50) -> dict:
    for _ in range(attempts):
        data = client.get(f"/api/v1/runs/{run_id}").json()
        if data["status"] in ("succeeded", "failed", "lost"):
            return data
        time.sleep(0.05)
    msg = "run did not finish in time"
    raise AssertionError(msg)


def _wait_queue_idle(client: TestClient, attempts: int = 100) -> list[dict]:
    """Poll until no queue item is running and the drain worker released."""
    for _ in range(attempts):
        items = client.get("/api/v1/queue").json()
        if not any(i["status"] == "running" for i in items):
            # one extra tick: let the worker clear queue_busy after its last item
            time.sleep(0.05)
            return client.get("/api/v1/queue").json()
        time.sleep(0.05)
    msg = "queue did not drain in time"
    raise AssertionError(msg)


class TestQueue:
    """Global work queue: add/run/remove/clear across projects (in-memory)."""

    @pytest.fixture()
    def two_seasons(self, project: Path) -> Path:
        # a second season under the same account + a second account, so the
        # cross-project draining can be exercised
        dirs = config.season_dirs(project, "acc", "s02")
        for path in dirs.values():
            path.mkdir(parents=True, exist_ok=True)
        (dirs["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        other = project / "acc2"
        other.mkdir()
        (other / "config.json").write_text(json.dumps({"version": 1, "account": "acc2"}), encoding="utf-8")
        dirs = config.season_dirs(project, "acc2", "s01")
        for path in dirs.values():
            path.mkdir(parents=True, exist_ok=True)
        (dirs["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        return project

    @pytest.fixture()
    def qclient(self, two_seasons: Path):
        # context-managed on purpose: it keeps ONE portal alive across
        # requests, so the background drain task keeps stepping between them
        # (the bare-client portal teardown would starve it)
        with TestClient(create_app(two_seasons)) as client:
            yield client

    def _add(self, client: TestClient, account: str, season: str, workflow: str = "caption") -> dict:
        response = client.post(
            "/api/v1/queue",
            json={"account": account, "season": season, "options": {"workflow": workflow}},
        )
        assert response.status_code == 200
        return response.json()[-1]

    def _wait_running(self, client: TestClient, item_id: str) -> None:
        """Wait until the queue item *item_id* is being executed."""
        deadline = time.monotonic() + 5.0
        while True:
            items = {i["id"]: i["status"] for i in client.get("/api/v1/queue").json()}
            if items.get(item_id) == "running":
                return
            assert time.monotonic() < deadline, "queue item never started"
            time.sleep(0.05)

    def test_drains_serially(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        order: list[str] = []

        def fake_captions(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            order.append(f"{account}/{season}")
            return 0

        monkeypatch.setattr(caption, "captions", fake_captions)
        self._add(qclient, "acc", "s01")
        self._add(qclient, "acc", "s02")
        self._add(qclient, "acc2", "s01")
        assert qclient.post("/api/v1/queue/run").status_code == 200
        items = _wait_queue_idle(qclient)
        assert [i["status"] for i in items] == ["succeeded"] * 3
        assert order == ["acc/s01", "acc/s02", "acc2/s01"]  # queue order, serial

    def test_added_mid_drain_is_picked_up(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        # the queue is the append-while-running surface: an item enqueued
        # after the drain started still executes, in order, on the same drain
        from app import caption

        release = threading.Event()
        order: list[str] = []

        def gate(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            if not order:
                release.wait(5.0)  # hold the first item until the second is added
            order.append(f"{account}/{season}")
            return 0

        monkeypatch.setattr(caption, "captions", gate)
        first = self._add(qclient, "acc", "s01")
        assert qclient.post("/api/v1/queue/run").status_code == 200
        self._wait_running(qclient, first["id"])
        self._add(qclient, "acc", "s02")  # joins the already-running drain
        release.set()
        items = _wait_queue_idle(qclient)
        assert [i["status"] for i in items] == ["succeeded", "succeeded"]
        assert order == ["acc/s01", "acc/s02"]

    def test_failure_stops_the_queue(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        seen: list[str] = []

        def boom(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            seen.append(f"{account}/{season}")
            if account == "acc" and season == "s01":
                msg = "deliberate failure"
                raise RuntimeError(msg)
            return 0

        monkeypatch.setattr(caption, "captions", boom)
        self._add(qclient, "acc", "s01")
        self._add(qclient, "acc", "s02")
        qclient.post("/api/v1/queue/run")
        items = _wait_queue_idle(qclient)
        assert [i["status"] for i in items] == ["failed", "pending"]
        assert items[0]["error"] == "deliberate failure"
        assert seen == ["acc/s01"]  # the item queued behind it never ran

    def test_reused_run_succeeds_with_a_note(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        # a workflow that generated nothing (everything already done) exits
        # EXIT_REUSED: the run + queue item stay succeeded, tagged with a
        # "reused" note, and the queue keeps draining behind it
        from app import caption

        order: list[str] = []

        def reused(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            order.append(f"{account}/{season}")
            return config.EXIT_REUSED

        monkeypatch.setattr(caption, "captions", reused)
        self._add(qclient, "acc", "s01")
        self._add(qclient, "acc", "s02")
        assert qclient.post("/api/v1/queue/run").status_code == 200
        items = _wait_queue_idle(qclient)
        assert [i["status"] for i in items] == ["succeeded"] * 2
        assert [i["note"] for i in items] == ["reused"] * 2
        assert order == ["acc/s01", "acc/s02"]  # a reused item does not stop the queue
        # the run record carries the same note
        run = qclient.get(f"/api/v1/runs/{items[0]['run_id']}").json()
        assert run["status"] == "succeeded"
        assert run["note"] == "reused"

    def test_remove_and_clear(self, qclient: TestClient):
        first = self._add(qclient, "acc", "s01")
        self._add(qclient, "acc", "s02")
        removed = qclient.delete(f"/api/v1/queue/{first['id']}")
        assert removed.status_code == 200
        assert [i["account"] + "/" + i["season"] for i in removed.json()] == ["acc/s02"]
        assert qclient.delete("/api/v1/queue/nope").status_code == 404
        cleared = qclient.delete("/api/v1/queue")
        assert cleared.json() == []

    def test_duplicate_pending_rejected(self, qclient: TestClient):
        self._add(qclient, "acc", "s01")
        response = qclient.post(
            "/api/v1/queue",
            json={"account": "acc", "season": "s01", "options": {"workflow": "caption"}},
        )
        assert response.status_code == 409

    def test_unknown_season_rejected(self, qclient: TestClient):
        response = qclient.post(
            "/api/v1/queue",
            json={"account": "acc", "season": "s09", "options": {"workflow": "caption"}},
        )
        assert response.status_code == 404

    def test_run_one_item_only(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        seen: list[str] = []

        def fake_captions(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            seen.append(f"{account}/{season}")
            return 0

        monkeypatch.setattr(caption, "captions", fake_captions)
        self._add(qclient, "acc", "s01")
        second = self._add(qclient, "acc", "s02")
        qclient.post(f"/api/v1/queue/{second['id']}/run")
        items = _wait_queue_idle(qclient)
        statuses = {i["account"] + "/" + i["season"]: i["status"] for i in items}
        assert statuses == {"acc/s01": "pending", "acc/s02": "succeeded"}
        assert seen == ["acc/s02"]  # the other item stays pending

    def test_run_while_busy_rejected(self, qclient: TestClient, monkeypatch: pytest.MonkeyPatch):
        from app import caption

        release = threading.Event()

        def blocking(root: Path, account: str, season: str, force: bool, tags: str = "", episodes: str = "") -> int:
            release.wait(5.0)
            return 0

        monkeypatch.setattr(caption, "captions", blocking)
        self._add(qclient, "acc", "s01")
        self._add(qclient, "acc", "s02")
        qclient.post("/api/v1/queue/run")
        deadline = time.monotonic() + 5.0
        while qclient.get("/api/v1/queue").json()[0]["status"] != "running":
            assert time.monotonic() < deadline
            time.sleep(0.05)
        again = qclient.post("/api/v1/queue/run")
        assert again.status_code == 409
        release.set()
        _wait_queue_idle(qclient)


class TestApiModels:
    def test_run_request_defaults(self):
        body = RunRequest(workflow="video")
        assert body.force is False
        assert body.preview is False

    def test_init_request_validation(self):
        from app.api_models import InitRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            InitRequest(account="BAD NAME!", season="s01", audio="a", image="b")

    def test_episode_duration_matches_the_config_range(self):
        from app.api_models import InitRequest, SeasonConfigRequest
        from pydantic import ValidationError

        # (0, 600] like config._validate_season_fields: the UI must be able to
        # PUT what the config itself accepts
        assert InitRequest(season="s01", audio="a", image="b", episode_duration=120).episode_duration == 120
        season = SeasonConfigRequest(provider="p", provider_model="m", resolution="1080p", aspect_ratio="9:16", episode_duration=600)
        assert season.episode_duration == 600
        with pytest.raises(ValidationError):
            InitRequest(season="s01", audio="a", image="b", episode_duration=601)


def test_tela_models_lists_safetensors(project: Path, client: TestClient):
    models = project / "models"
    (models / "diffusion_models").mkdir(parents=True)
    (models / "loras").mkdir()
    (models / "diffusion_models" / "b-model.safetensors").write_bytes(b"b")
    (models / "diffusion_models" / "a-model.safetensors").write_bytes(b"a")
    (models / "loras" / "y-lora.safetensors").write_bytes(b"y")
    (models / "loras" / "x-lora.safetensors").write_bytes(b"x")
    (models / "loras" / "notes.txt").write_text("decoy", encoding="utf-8")
    body = client.get("/api/v1/tela/models", params={"models_dir": str(models)}).json()
    assert body == {"models": ["a-model.safetensors", "b-model.safetensors"], "loras": ["x-lora.safetensors", "y-lora.safetensors"]}
    # a missing folder and an empty query both 404 so the UI keeps stored values
    missing = client.get("/api/v1/tela/models", params={"models_dir": str(project / "nope")})
    assert missing.status_code == 404
    empty = client.get("/api/v1/tela/models")
    assert empty.status_code == 404
