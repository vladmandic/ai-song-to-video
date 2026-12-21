"""Unit tests for app/video.py manifest logic and app/caption.py helpers (PLAN-4)."""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from app import video as video_module
from app.config import ConfigError
from app.video import (
    EpisodeEntry,
    Manifest,
    clamp_duration,
    entry_is_current,
    load_manifest,
    needs_compress,
    needs_generation,
    parse_episodes_filter,
    request_kwargs,
    save_manifest,
    video_name,
)


@dataclass
class FakeCfg:
    account: str = "testacc"
    season: str = "s01"
    song: str = "song-californication"
    song_file: str = "testacc-s01-song.mp3"
    aspect_ratio: str = "9:16"
    episode_duration: float = 15.0


class TestClampDuration:
    @pytest.mark.parametrize(
        ("given", "expected"),
        [(0.5, 3), (2.0, 3), (3.0, 3), (7.4, 7), (12.6, 13), (15.0, 15), (60.0, 15)],
    )
    def test_clamp(self, given, expected):
        assert clamp_duration(given) == expected


class TestEpisodeFilter:
    def test_parse(self):
        assert parse_episodes_filter("e01,e03") == ["e01", "e03"]
        assert parse_episodes_filter("") == []

    def test_duplicates(self):
        with pytest.raises(ConfigError, match="duplicate"):
            parse_episodes_filter("e01,e01")

    def test_invalid(self):
        with pytest.raises(ConfigError, match="invalid episode"):
            parse_episodes_filter("e100")


class TestManifestRoundtrip:
    def test_save_load(self, tmp_path):
        dirs = {"video": tmp_path}
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.file = "s01-e01-testacc-song.mp4"
        entry.prompt_sha256 = "abc"
        save_manifest(dirs, manifest)
        loaded = load_manifest(dirs)
        assert loaded.entries["e01"].status == "completed"
        assert loaded.entries["e01"].prompt_sha256 == "abc"

    def test_load_missing_is_empty(self, tmp_path):
        assert load_manifest({"video": tmp_path}).entries == {}

    def test_unknown_fields_ignored(self, tmp_path):
        path = tmp_path / "manifest.json"
        path.write_text(
            '{"version": 1, "entries": {"e01": {"id": "e01", "future_field": 1}}}',
            encoding="utf-8",
        )
        loaded = load_manifest({"video": tmp_path})
        assert loaded.entries["e01"].id == "e01"

    def test_bad_version(self, tmp_path):
        path = tmp_path / "manifest.json"
        path.write_text('{"version": 2, "entries": {}}', encoding="utf-8")
        with pytest.raises(ConfigError, match="version"):
            load_manifest({"video": tmp_path})


class TestPlanJobs:
    def _setup(self, tmp_path):
        prompt_dir = tmp_path / "prompt"
        prompt_dir.mkdir()
        (prompt_dir / "s01-e01.txt").write_text("prompt e01\n", encoding="utf-8")
        (prompt_dir / "s01-e02.txt").write_text("prompt e02\n", encoding="utf-8")
        return prompt_dir

    def test_missing_prompt_file_counts_as_failure(self, tmp_path):
        prompt_dir = self._setup(tmp_path)
        (prompt_dir / "s01-e02.txt").unlink()
        manifest = Manifest()
        jobs, failures = video_module.plan_jobs(
            ["e01", "e02"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False
        )
        assert failures == 1
        assert [job.episode for job in jobs] == ["e01"]
        assert not jobs[0].compress_only

    def test_completed_entry_skipped(self, tmp_path):
        prompt_dir = self._setup(tmp_path)
        sha = video_module.prompt_sha256(prompt_dir / "s01-e01.txt")
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.prompt_sha256 = sha
        entry.file = "s01-e01-testacc-song.mp4"
        entry.compress = "done"
        (tmp_path / entry.file).write_bytes(b"x")
        jobs, failures = video_module.plan_jobs(
            ["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False
        )
        assert failures == 0
        assert jobs == []

    def test_failed_entry_queued(self, tmp_path):
        prompt_dir = self._setup(tmp_path)
        manifest = Manifest()
        manifest.entry("e01").status = "failed"
        jobs, failures = video_module.plan_jobs(
            ["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False
        )
        assert failures == 0
        assert [job.episode for job in jobs] == ["e01"]

    def test_compress_only_retry(self, tmp_path):
        prompt_dir = self._setup(tmp_path)
        sha = video_module.prompt_sha256(prompt_dir / "s01-e01.txt")
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.prompt_sha256 = sha
        entry.file = "s01-e01-testacc-song.mp4"
        entry.compress = "failed"
        (tmp_path / entry.file).write_bytes(b"x")
        jobs, _failures = video_module.plan_jobs(
            ["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False
        )
        assert len(jobs) == 1
        assert jobs[0].compress_only
        assert not jobs[0].force


class TestTransitions:
    def test_skip_completed_matching_sha(self, tmp_path):
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.prompt_sha256 = "sha1"
        entry.file = "s01-e01-testacc-song.mp4"
        (tmp_path / entry.file).write_bytes(b"x")
        assert entry_is_current(entry, "sha1", {"video": tmp_path})

    def test_stale_sha_not_current(self, tmp_path):
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.prompt_sha256 = "sha1"
        entry.file = "f.mp4"
        (tmp_path / "f.mp4").write_bytes(b"x")
        assert not entry_is_current(entry, "sha2", {"video": tmp_path})

    def test_missing_file_not_current(self):
        entry = EpisodeEntry(id="e01", status="completed", prompt_sha256="sha1", file="f.mp4")
        assert not entry_is_current(entry, "sha1", {"video": Path("/nonexistent-dir-xyz")})

    def test_retry_failed(self):
        entry = EpisodeEntry(id="e01", status="failed")
        assert needs_generation(entry, "sha1")

    def test_failed_with_matching_sha_retried(self):
        entry = EpisodeEntry(id="e01", status="failed", prompt_sha256="sha1", file="f.mp4")
        assert needs_generation(entry, "sha1")
        assert not entry_is_current(entry, "sha1", {"video": Path("/nonexistent-dir-xyz")})

    def test_stale_prompt_regenerates(self):
        entry = EpisodeEntry(id="e01", status="completed", prompt_sha256="old")
        assert needs_generation(entry, "new")

    def test_completed_matching_sha_no_generation(self):
        entry = EpisodeEntry(id="e01", status="completed", prompt_sha256="sha1")
        assert not needs_generation(entry, "sha1")

    def test_compress_states(self):
        entry = EpisodeEntry(id="e01", file="f.mp4", compress="failed")
        assert needs_compress(entry)
        entry.compress = "done"
        assert not needs_compress(entry)
        entry.compress = "pending"
        entry.file = ""
        assert not needs_compress(entry)  # nothing generated yet


class TestVideoName:
    def test_name(self):
        assert video_name(FakeCfg(), "e01") == "s01-e01.mp4"


class TestStubDataUri:
    def test_data_uri_stubbed_with_byte_count(self):
        payload = base64.b64encode(b"x" * 300).decode("ascii")
        uri = f"data:image/jpeg;base64,{payload}"
        stubbed = video_module.llm_tools.stub_data_uri(uri)
        assert stubbed == "data:image/jpeg;base64,<300 bytes - b64 omitted>"

    def test_non_data_uri_passes_through(self):
        assert video_module.llm_tools.stub_data_uri("https://cdn/img.jpg") == "https://cdn/img.jpg"


class TestRequestKwargs:
    def test_generate_audio_disabled(self):
        kwargs = request_kwargs(FakeCfg(), duration=12, quality="480p")  # type: ignore[arg-type]
        assert kwargs == {
            "duration": 12,
            "quality": "480p",
            "aspect_ratio": "9:16",
            "generate_audio": False,
        }


class TestCaptureWireRequest:
    def test_writes_json_with_stubbed_image(self, tmp_path, monkeypatch):
        cfg = FakeCfg()
        cfg.provider = "pixverse"  # type: ignore[attr-defined]
        cfg.provider_model = "v7"  # type: ignore[attr-defined]
        image = tmp_path / "char.jpg"
        image.write_bytes(b"y" * 64)
        dirs = {"video": tmp_path}
        name = video_module.capture_wire_request(
            dirs,
            "e01",
            "s01",
            cfg,
            "PROMPT BODY",
            image,
            15,
            "1080p",  # type: ignore[arg-type]
        )
        assert name == "s01-e01.request.json"
        payload = json.loads((tmp_path / name).read_text())
        assert payload["prompt"] == "PROMPT BODY"
        assert payload["model"] == "v7"
        assert payload["workflow"] == "reference-to-video"
        ref = payload["image_references"][0]
        assert ref["ref_name"] == "character"
        assert "64 bytes" in ref["image_url"]
        assert "base64," in ref["image_url"]
        assert payload["generate_audio"] is False


class TestBackfillWireResponses:
    def test_reconstructs_from_manifest(self, tmp_path):
        dirs = {"video": tmp_path}
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.request_id = "441841398045468"
        entry.provider = "pixverse"
        entry.model = "v7"
        entry.url = "https://media.example.com/v.mp4"
        entry.credits = 480.0
        entry.file = "s01-e01.mp4"
        entry.finished_at = "2026-12-21T16:03:52"
        manifest.entry("e02").status = "pending"
        save_manifest(dirs, manifest)

        updated = video_module.backfill_wire_responses(dirs, "s01")

        path = tmp_path / "s01-e01.response.json"
        assert updated.entries["e01"].wire_response == "s01-e01.response.json"
        payload = json.loads(path.read_text())
        assert payload["request_id"] == "441841398045468"
        assert payload["status"] == "completed"
        assert payload["media_url"] == ["https://media.example.com/v.mp4"]
        assert payload["credits"] == 480.0
        assert payload["raw_response"] is None
        assert "reconstructed" in payload["note"]
        # pending entries are not backfilled
        assert updated.entries["e02"].wire_response == ""
        assert not (tmp_path / "s01-e02.response.json").exists()

    def test_existing_file_not_overwritten(self, tmp_path):
        dirs = {"video": tmp_path}
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.request_id = "1"
        entry.url = "https://media.example.com/v.mp4"
        (tmp_path / "s01-e01.response.json").write_text('{"real": true}')
        save_manifest(dirs, manifest)

        updated = video_module.backfill_wire_responses(dirs, "s01")

        assert json.loads((tmp_path / "s01-e01.response.json").read_text()) == {"real": True}
        assert updated.entries["e01"].wire_response == "s01-e01.response.json"
