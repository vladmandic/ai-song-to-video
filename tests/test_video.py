"""Unit tests for app/video.py manifest logic and app/caption.py helpers (PLAN-4)."""

# signature-mirroring fakes and fixture params intentionally ignore their names
# pylint: disable=unused-argument

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from app import caption as caption_module
from app import video as video_module
from app.config import ConfigError
from app.prompts import BODY_SEP
from app.video import (
    EpisodeEntry,
    Manifest,
    clamp_duration,
    entry_is_current,
    load_manifest,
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
    provider: str = "pixverse"
    provider_model: str = "v7"
    mode: str = "audio"


class TestClampDuration:
    @pytest.mark.parametrize(
        ("given", "expected"),
        [(0.5, 3), (2.0, 3), (3.0, 3), (7.4, 7), (15.0, 15), (60.0, 60), (75.9, 60)],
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
        assert not load_manifest({"video": tmp_path}).entries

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
        jobs, failures = video_module.plan_jobs(["e01", "e02"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False)
        assert failures == 1
        assert [job.episode for job in jobs] == ["e01"]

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
        jobs, failures = video_module.plan_jobs(["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False)
        assert failures == 0
        assert not jobs

    def test_failed_entry_queued(self, tmp_path):
        prompt_dir = self._setup(tmp_path)
        manifest = Manifest()
        manifest.entry("e01").status = "failed"
        jobs, failures = video_module.plan_jobs(["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False)
        assert failures == 0
        assert [job.episode for job in jobs] == ["e01"]

    def test_unfinalized_entry_skips_generation(self, tmp_path):
        # a failed compress belongs to the finalize workflow: the render
        # survived, so the video step must not re-spend credits on it
        prompt_dir = self._setup(tmp_path)
        sha = video_module.prompt_sha256(prompt_dir / "s01-e01.txt")
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.prompt_sha256 = sha
        entry.file = "s01-e01-testacc-song.mp4"
        entry.compress = "failed"
        (tmp_path / entry.file).write_bytes(b"x")
        jobs, failures = video_module.plan_jobs(["e01"], manifest, prompt_dir, FakeCfg(), {"video": tmp_path}, False, False)
        assert failures == 0
        assert not jobs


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

    def test_vidlab_maps_quality_to_resolution(self):
        cfg = FakeCfg()
        cfg.provider = "vidlab"
        kwargs = request_kwargs(cfg, duration=12, quality="480p")  # type: ignore[arg-type]
        assert kwargs["resolution"] == "480p"
        assert "quality" not in kwargs

    def test_vidlab_audio_season_sends_no_generate_audio(self):
        cfg = FakeCfg()
        cfg.provider = "vidlab"
        kwargs = request_kwargs(cfg, duration=12, quality="1080p")  # type: ignore[arg-type]
        # both muse models refuse the generate_audio field entirely, and the
        # song segment is re-muxed in 7b anyway - audio seasons send nothing
        assert "generate_audio" not in kwargs

    def test_vidlab_story_season_requests_generated_audio(self):
        cfg = FakeCfg(provider="vidlab", mode="story")
        kwargs = request_kwargs(cfg, duration=12, quality="1080p")  # type: ignore[arg-type]
        assert kwargs["generate_audio"] is True


class TestCaptureWireRequest:
    def test_writes_json_with_stubbed_image(self, tmp_path):
        cfg = FakeCfg()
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

    def test_vidlab_capture_shape(self, tmp_path):
        cfg = FakeCfg()
        cfg.provider = "vidlab"
        cfg.provider_model = "magi-2"
        image = tmp_path / "char.jpg"
        image.write_bytes(b"y" * 64)
        dirs = {"video": tmp_path}
        name = video_module.capture_wire_request(
            dirs,
            "e01",
            "s01",
            cfg,
            "@character sings @sound",
            image,
            15,
            "1080p",  # type: ignore[arg-type]
        )
        payload = json.loads((tmp_path / name).read_text())
        assert payload["endpoint"] == "vidlab.submit"
        assert payload["model"] == "magi-2"
        assert payload["prompt"] == "@Image 1 sings @Audio 1"
        assert len(payload["image"]) == 1
        assert "64 bytes" in payload["image"][0]
        assert payload["resolution"] == "1080p"
        assert "quality" not in payload
        assert "image_references" not in payload

    def test_vidlab_capture_omits_audios_for_models_that_take_none(self, tmp_path, monkeypatch) -> None:
        # kling-4.0 has no audio-reference fields: the capture must not record
        # audios the adapter would drop anyway
        cfg = FakeCfg()
        cfg.provider = "vidlab"
        cfg.provider_model = "kling-4.0"
        image = tmp_path / "char.jpg"
        image.write_bytes(b"y" * 64)
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        dirs = {"video": tmp_path}
        name = video_module.capture_wire_request(
            dirs,
            "e01",
            "s01",
            cfg,
            "@character sings @sound",
            image,
            15,
            "720p",  # type: ignore[arg-type]
            ref_audio=segment,
        )
        payload = json.loads((tmp_path / name).read_text())
        assert "audios" not in payload
        assert len(payload["image"]) == 1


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


@dataclass
class SubmitCfg:
    provider: str = "pixverse"
    provider_model: str = "v7"
    aspect_ratio: str = "9:16"
    episode_duration: float = 15.0


class FakeBusyAdapter:
    """Records submits; replays queued exceptions before returning ok."""

    def __init__(self, errors: list[Exception], img_id: int = 7):
        self.errors = list(errors)
        self.img_id = img_id
        self.calls: list[list[dict]] = []

    def submit(self, **kwargs):
        self.calls.append([dict(ref) for ref in kwargs["image_references"]])
        if self.errors:
            raise self.errors.pop(0)
        return object()


def _busy_error(message: str = "429: PixVerse ErrCode 500044: busy") -> Exception:
    from cli.core import HttpProviderError

    return HttpProviderError(429, message)


class TestSubmitEpisodeRetries:
    def test_busy_error_is_retried_not_failed(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        adapter = FakeBusyAdapter([_busy_error(), _busy_error()])
        monkeypatch.setattr(video_module.time, "sleep", lambda _s: None)
        result = video_module.submit_episode(adapter, SubmitCfg(), "prompt", image, duration=10, quality="1080p")
        assert result is not None
        # both submits used the same (data-uri) references; no img-id fallback
        assert len(adapter.calls) == 3
        assert all("image_url" in ref for call in adapter.calls for ref in call)

    def test_busy_error_exhausted_raises_without_img_id_fallback(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        adapter = FakeBusyAdapter([_busy_error()] * (video_module.SUBMIT_MAX_ATTEMPTS))
        monkeypatch.setattr(video_module.time, "sleep", lambda _s: None)
        with pytest.raises(Exception, match="500044"):
            video_module.submit_episode(adapter, SubmitCfg(), "prompt", image, duration=10, quality="1080p")
        # exhausted on the data-uri strategy: no wasted img-id attempt
        assert len(adapter.calls) == video_module.SUBMIT_MAX_ATTEMPTS

    def test_non_busy_error_falls_back_to_img_id(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        first = OSError(36, f"File name too long: {video_module.__name__}")
        adapter = FakeBusyAdapter([first])
        monkeypatch.setattr(video_module, "_IMG_ID_CACHE", {str(image): 42})
        result = video_module.submit_episode(adapter, SubmitCfg(), "prompt", image, duration=10, quality="1080p")
        assert result is not None
        assert len(adapter.calls) == 2
        assert any("img_id" in ref for ref in adapter.calls[1])
        assert video_module.REF_STRATEGY == "img-id"


@dataclass
class VidlabSubmitCfg:
    provider: str = "vidlab"
    provider_model: str = "magi-2"
    aspect_ratio: str = "9:16"
    episode_duration: float = 15.0


class RecordingAdapter:
    """Records every submit kwargs dict; replays queued exceptions first."""

    def __init__(self, errors: list[Exception] | None = None):
        self.errors = list(errors or [])
        self.calls: list[dict] = []

    def submit(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return object()


class TestVidlabSubmit:
    """The vidlab provider submits native reference media kwargs (PLAN-11)."""

    def test_reference_kwargs_and_token_rewriting(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3")
        vocals = tmp_path / "e01-vocals.mp3"
        vocals.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        adapter = RecordingAdapter()
        result = video_module.submit_episode(
            adapter,
            VidlabSubmitCfg(),
            "@character sings @sound with @vocals",
            image,
            duration=10,
            quality="1080p",
            ref_audio=segment,
            vocals=vocals,
        )
        assert result is not None
        assert len(adapter.calls) == 1
        call = adapter.calls[0]
        assert call["model"] == "magi-2"
        assert call["workflow"] == "reference-to-video"
        # the prompt keeps its sha-tracked tokens on disk; only the wire body cites the attachments positionally
        assert call["prompt"] == "@Image 1 sings @Audio 1 with @Audio 2"
        assert call["image"] == [video_module.llm_tools.image_data_uri(image)]
        assert call["audios"] == [str(segment), str(vocals)]  # the adapter uploads them
        assert call["resolution"] == "1080p"
        assert "quality" not in call
        assert "image_references" not in call
        assert "audio_references" not in call

    def test_data_uri_failure_falls_back_to_local_path(self, tmp_path) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        adapter = RecordingAdapter([OSError(36, "File name too long")])
        result = video_module.submit_episode(adapter, VidlabSubmitCfg(), "@character", image, duration=10, quality="1080p")
        assert result is not None
        assert len(adapter.calls) == 2
        assert adapter.calls[0]["image"][0].startswith("data:")
        # the fallback hands the LOCAL PATH to the vidlab adapter, which uploads it
        assert adapter.calls[1]["image"] == [str(image)]

    def test_kling40_omits_audio_references(self, tmp_path, monkeypatch) -> None:
        # kling-4.0 takes no audio-reference fields: the app skips them so the
        # recorded request matches what the adapter would actually send
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3")
        vocals = tmp_path / "e01-vocals.mp3"
        vocals.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        adapter = RecordingAdapter()
        cfg = VidlabSubmitCfg()
        cfg.provider_model = "kling-4.0"
        result = video_module.submit_episode(
            adapter,
            cfg,
            "@character sings @sound with @vocals",
            image,
            duration=10,
            quality="720p",
            ref_audio=segment,
            vocals=vocals,
        )
        assert result is not None
        call = adapter.calls[0]
        assert call["model"] == "kling-4.0"
        assert "audios" not in call
        assert call["image"] == [video_module.llm_tools.image_data_uri(image)]
        assert call["resolution"] == "720p"


class TestVidlabTakesAudios:
    def test_model_without_audio_refs(self) -> None:
        assert video_module.vidlab_takes_audios("kling-4.0") is False

    def test_models_with_audio_refs(self) -> None:
        assert video_module.vidlab_takes_audios("magi-2") is True
        assert video_module.vidlab_takes_audios("muse-video-2") is True

    def test_unknown_models_opt_in_to_audios(self) -> None:
        # unknown models keep the legacy pass-through behaviour
        assert video_module.vidlab_takes_audios("vidlab-video-2") is True


class TestKieRequestKwargs:
    """The kie provider drives its submit params from cli.kie.MODEL_LIMITS."""

    def test_pixverse_v7_renames_preset_and_switch(self):
        cfg = FakeCfg(provider="kie", provider_model="pixverse-v7/reference-to-video")
        kwargs = request_kwargs(cfg, duration=12, quality="1080p")  # type: ignore[arg-type]
        assert kwargs == {
            "duration": 12,
            "quality": "1080p",
            "aspect_ratio": "9:16",
            "generate_audio_switch": False,
        }

    def test_muse_renames_aspect_field_and_has_no_switch(self):
        cfg = FakeCfg(provider="kie", provider_model="muse/video-2-0", mode="story")
        kwargs = request_kwargs(cfg, duration=10, quality="720p")  # type: ignore[arg-type]
        assert kwargs["ratio"] == "9:16"
        assert "aspect_ratio" not in kwargs
        # muse always generates sound and refuses a switch field
        assert "generate_audio" not in kwargs

    def test_kling40_has_no_audio_switch(self):
        cfg = FakeCfg(provider="kie", provider_model="kling-4.0/reference-to-video")
        kwargs = request_kwargs(cfg, duration=10, quality="480p")  # type: ignore[arg-type]
        assert kwargs["resolution"] == "480p"
        assert kwargs["aspect_ratio"] == "9:16"
        for key in ("generate_audio", "generate_audio_switch", "audio"):
            assert key not in kwargs

    def test_happywan_story_season_requests_generated_audio(self):
        cfg = FakeCfg(provider="kie", provider_model="happywan/video", mode="story")
        kwargs = request_kwargs(cfg, duration=10, quality="1080p")  # type: ignore[arg-type]
        assert kwargs["audio"] is True

    def test_unknown_model_sends_shared_params_only(self):
        cfg = FakeCfg(provider="kie", provider_model="sora-2")
        kwargs = request_kwargs(cfg, duration=10, quality="1080p")  # type: ignore[arg-type]
        assert kwargs == {"duration": 10, "quality": "1080p", "aspect_ratio": "9:16"}


class TestKiePrompt:
    def test_pixverse_v7_named_references(self):
        prompt = video_module._kie_prompt(  # pylint: disable=protected-access
            "pixverse-v7/reference-to-video", "@character sings @sound with @vocals", True, True
        )
        assert prompt == "@Image1 sings @Audio1 with @Audio2"

    def test_vocals_only_takes_first_audio_slot(self):
        prompt = video_module._kie_prompt("muse/video-2-0", "@character with @vocals", False, True)  # pylint: disable=protected-access
        assert prompt == "@Image1 with @Audio1"

    def test_kling40_mentions(self):
        prompt = video_module._kie_prompt("kling-4.0/reference-to-video", "@character sings @sound", True, False)  # pylint: disable=protected-access
        assert prompt == "@image_1 sings @Voice1"

    def test_happywan_bare_names(self):
        prompt = video_module._kie_prompt("happywan/video", "@character with @sound", True, False)  # pylint: disable=protected-access
        assert prompt == "Image1 with Audio1"

    def test_magi2_prose(self):
        prompt = video_module._kie_prompt(  # pylint: disable=protected-access
            "magi-2/reference-to-video", "@character sings @sound with @vocals", True, True
        )
        assert prompt == "the first reference image sings the first reference audio with the second reference audio"

    def test_unknown_model_untouched(self):
        prompt = video_module._kie_prompt("sora-2", "@character sings @sound", True, True)  # pylint: disable=protected-access
        assert prompt == "@character sings @sound"


@dataclass
class KieSubmitCfg:
    provider: str = "kie"
    provider_model: str = "pixverse-v7/reference-to-video"
    aspect_ratio: str = "9:16"
    episode_duration: float = 15.0


class TestKieSubmit:
    """The kie provider submits local paths; its adapter uploads them (PLAN-12)."""

    def test_reference_kwargs_and_token_rewriting(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3")
        vocals = tmp_path / "e01-vocals.mp3"
        vocals.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        adapter = RecordingAdapter()
        result = video_module.submit_episode(
            adapter,
            KieSubmitCfg(),
            "@character sings @sound with @vocals",
            image,
            duration=10,
            quality="1080p",
            ref_audio=segment,
            vocals=vocals,
        )
        assert result is not None
        # kie references must be public URLs: no data-URI strategy, one call
        assert len(adapter.calls) == 1
        call = adapter.calls[0]
        assert call["model"] == "pixverse-v7/reference-to-video"
        assert call["workflow"] == "reference-to-video"
        # the prompt keeps its sha-tracked tokens on disk; only the wire body cites the attachments
        assert call["prompt"] == "@Image1 sings @Audio1 with @Audio2"
        assert call["image"] == [str(image)]  # the adapter uploads the local file
        assert call["audios"] == [str(segment), str(vocals)]  # the adapter uploads them
        assert call["quality"] == "1080p"
        assert call["generate_audio_switch"] is False
        assert "resolution" not in call
        assert "image_references" not in call
        assert "audio_references" not in call

    def test_kling40_capture_shape(self, tmp_path, monkeypatch) -> None:
        cfg = FakeCfg()
        cfg.provider = "kie"
        cfg.provider_model = "kling-4.0/reference-to-video"
        image = tmp_path / "char.jpg"
        image.write_bytes(b"y" * 64)
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        dirs = {"video": tmp_path}
        name = video_module.capture_wire_request(
            dirs,
            "e01",
            "s01",
            cfg,
            "@character sings @sound",
            image,
            15,
            "720p",  # type: ignore[arg-type]
            ref_audio=segment,
        )
        payload = json.loads((tmp_path / name).read_text())
        assert payload["endpoint"] == "kie.submit"
        assert payload["model"] == "kling-4.0/reference-to-video"
        assert payload["prompt"] == "@image_1 sings @Voice1"
        assert payload["image"] == [str(image)]
        assert payload["audios"] == [str(segment)]
        assert payload["resolution"] == "720p"
        assert payload["aspect_ratio"] == "9:16"
        for key in ("generate_audio", "generate_audio_switch", "audio"):
            assert key not in payload


class FullEpCfg:
    season = "s01"
    song_file = "song.mp3"


class TestMaybeConcatFull:
    def _setup(self, tmp_path):
        dirs = {"video": tmp_path, "audio": tmp_path}
        (tmp_path / "song.mp3").write_bytes(b"audio")
        episodes = [{"id": "e01"}, {"id": "e02"}]
        manifest = Manifest()
        for ep in ("e01", "e02"):
            part = tmp_path / f"s01-{ep}.mp4"
            part.write_bytes(b"video")
            manifest.entries[ep] = EpisodeEntry(id=ep, status="completed", file=part.name)
        return dirs, manifest, episodes

    def test_overlays_song_audio_after_concat(self, tmp_path, monkeypatch) -> None:
        dirs, manifest, episodes = self._setup(tmp_path)
        calls: list[str] = []

        def fake_concat(_parts, out):
            calls.append("concat")
            out.write_bytes(b"full-video")
            return out

        def fake_mux(_video, _audio, out):
            calls.append("mux")
            out.write_bytes(b"full-with-song")
            return out

        monkeypatch.setattr(video_module.ffmpeg_tools, "concat_videos", fake_concat)
        monkeypatch.setattr(video_module.ffmpeg_tools, "mux_audio", fake_mux)

        video_module.maybe_concat_full(FullEpCfg(), dirs, manifest, episodes, preview=False, force=False)

        assert calls == ["concat", "mux"]
        full = tmp_path / "s01-full.mp4"
        assert full.read_bytes() == b"full-with-song"
        assert not (tmp_path / "s01-full.mp4.song.mp4").exists()  # temp replaced

    def test_keeps_concat_audio_when_song_missing(self, tmp_path, monkeypatch) -> None:
        dirs, manifest, episodes = self._setup(tmp_path)
        (tmp_path / "song.mp3").unlink()
        calls: list[str] = []

        def fake_concat(_parts, out):
            calls.append("concat")
            out.write_bytes(b"full-video")
            return out

        monkeypatch.setattr(video_module.ffmpeg_tools, "concat_videos", fake_concat)
        monkeypatch.setattr(
            video_module.ffmpeg_tools,
            "mux_audio",
            lambda *a: calls.append("mux"),
        )

        video_module.maybe_concat_full(FullEpCfg(), dirs, manifest, episodes, preview=False, force=False)

        assert calls == ["concat"]

    def test_idempotent_skip_when_up_to_date(self, tmp_path, monkeypatch) -> None:
        dirs, manifest, episodes = self._setup(tmp_path)
        full = tmp_path / "s01-full.mp4"
        full.write_bytes(b"full-video")
        monkeypatch.setattr(video_module.ffmpeg_tools, "concat_videos", lambda parts, out: out)
        monkeypatch.setattr(
            video_module.ffmpeg_tools,
            "mux_audio",
            lambda *a: pytest.fail("should not re-run"),
        )

        video_module.maybe_concat_full(FullEpCfg(), dirs, manifest, episodes, preview=False, force=False)


@dataclass
class RunCfg:
    """Config surface run_episode / plan_jobs touch."""

    season: str = "s01"
    provider: str = "pixverse"
    provider_model: str = "v7"
    aspect_ratio: str = "9:16"
    episode_duration: float = 15.0
    episode_count: int = 1
    resolution: str = "1080p"
    song_file: str = "song.mp3"
    ref_audio: bool = False


class TestInterruptedRunRecovery:
    """An episode generated but never finalized must not re-spend credits."""

    def test_pending_entry_with_raw_render_is_adopted(self, tmp_path, monkeypatch) -> None:
        dirs = {
            "audio": tmp_path / "audio",
            "asr": tmp_path / "asr",
            "video": tmp_path / "video",
            video_module.RAW_DIR: tmp_path / "raw",
        }
        for path in dirs.values():
            path.mkdir(parents=True)
        (dirs["audio"] / "e01-seg.mp3").write_bytes(b"seg")
        (dirs[video_module.RAW_DIR] / "s01-e01.mp4").write_bytes(b"raw")
        prompt_dir = tmp_path / "prompt"
        prompt_dir.mkdir()
        prompt_file = prompt_dir / "s01-e01.txt"
        prompt_file.write_text(f"header: x\n{BODY_SEP}body text", encoding="utf-8")
        episodes = [{"id": "e01", "start": 0.0, "end": 12.0, "file": "e01-seg.mp3"}]
        manifest = Manifest()
        entry = manifest.entry("e01")
        # the crashed-run state: submitted + rendered, never marked completed.
        # prompt_sha256 records the prompt the raw render was made from
        entry.status = "pending"
        entry.request_id = "42"
        entry.prompt_sha256 = video_module.prompt_sha256(prompt_file)
        entry.credits = 480.0
        adapter = FakeBusyAdapter([])
        ok = video_module.run_episode(
            adapter,
            RunCfg(),
            dirs,
            manifest,
            "e01",
            prompt_file,
            prompt_file,  # char_image unused on the adoption path
            episodes,
            preview=False,
            force=False,
        )
        assert ok
        assert not adapter.calls  # adopted, never re-submitted
        assert entry.status == "completed"
        assert entry.file == "s01-e01.mp4"
        # the mux/compress belongs to the finalize workflow: the entry waits
        # there with compress still pending
        assert entry.compress == "pending"
        assert not (dirs["video"] / "s01-e01.mp4").exists()

    def test_pending_raw_render_is_not_adopted_after_a_prompt_edit(self, tmp_path) -> None:
        # an interrupted render is only adoptable for the prompt it came from:
        # once the prompt file changes, the stale raw file must re-render
        dirs = {
            "audio": tmp_path / "audio",
            "asr": tmp_path / "asr",
            "video": tmp_path / "video",
            video_module.RAW_DIR: tmp_path / "raw",
        }
        for path in dirs.values():
            path.mkdir(parents=True)
        (dirs["audio"] / "e01-seg.mp3").write_bytes(b"seg")
        (dirs[video_module.RAW_DIR] / "s01-e01.mp4").write_bytes(b"raw")
        prompt_dir = tmp_path / "prompt"
        prompt_dir.mkdir()
        prompt_file = prompt_dir / "s01-e01.txt"
        prompt_file.write_text(f"header: x\n{BODY_SEP}edited body", encoding="utf-8")
        episodes = [{"id": "e01", "start": 0.0, "end": 12.0, "file": "e01-seg.mp3"}]
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "pending"
        entry.request_id = "42"
        entry.prompt_sha256 = "sha-of-the-prompt-the-raw-render-was-made-from"
        # the adapter fails on submit: what matters is that a submit happened
        # at all (the stale raw render was NOT adopted)
        adapter = FakeBusyAdapter([RuntimeError("provider down")])
        ok = video_module.run_episode(
            adapter,
            RunCfg(),
            dirs,
            manifest,
            "e01",
            prompt_file,
            prompt_file,
            episodes,
            preview=False,
            force=False,
        )
        # it went to the provider instead of adopting the stale file: the
        # adapter has no media, so the episode fails - that is the point
        assert not ok
        assert entry.status == "failed"
        assert entry.file == "" or entry.file != "s01-e01.mp4"
        assert adapter.calls  # a fresh submit was made, not an adoption

    def test_missing_deliverable_with_raw_skips_generation(self, tmp_path) -> None:
        # the finalized file is gone but the raw render survived: the video
        # step skips (no credits), finalize redoes the local steps
        dirs = {
            "audio": tmp_path,
            "video": tmp_path,
            video_module.RAW_DIR: tmp_path / "raw",
        }
        dirs[video_module.RAW_DIR].mkdir()
        prompt_dir = tmp_path / "prompt"
        prompt_dir.mkdir()
        prompt_file = prompt_dir / "s01-e01.txt"
        prompt_file.write_text("body", encoding="utf-8")
        sha = video_module.prompt_sha256(prompt_file)
        (dirs[video_module.RAW_DIR] / "s01-e01.mp4").write_bytes(b"raw")
        manifest = Manifest()
        entry = manifest.entry("e01")
        entry.status = "completed"
        entry.file = "s01-e01.mp4"
        entry.prompt_sha256 = sha
        jobs, failures = video_module.plan_jobs(["e01"], manifest, prompt_dir, RunCfg(), dirs, preview=False, force=False)
        assert failures == 0
        assert not jobs


class TestRefAudio:
    def test_build_audio_references_vidlab_returns_paths(self, tmp_path, monkeypatch) -> None:
        segment = tmp_path / "seg.mp3"
        segment.write_bytes(b"ID3")
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda _p: 12.0)
        refs = video_module.build_audio_references(segment, provider="vidlab")
        assert refs == [str(segment)]  # the vidlab adapter uploads at submit time

    def test_build_audio_references_cached_upload(self, tmp_path, monkeypatch) -> None:
        segment = tmp_path / "e01-seg.mp3"
        segment.write_bytes(b"ID3-fake")
        video_module._AUDIO_MEDIA_ID_CACHE.clear()  # pylint: disable=protected-access
        uploads: list[str] = []

        class FakeUploader:
            def upload_media_file(self, path: str) -> int:
                uploads.append(path)
                return 55

        # a short episode segment passes the provider's 30 s audio budget
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda p: 12.0)
        monkeypatch.setattr(video_module, "_UPLOADER", FakeUploader())
        first = video_module.build_audio_references(segment)
        second = video_module.build_audio_references(segment)
        assert first == [{"ref_name": "sound", "audio_media_id": 55}]
        assert second == first  # served from the per-file cache
        assert uploads == [str(segment)]  # uploaded exactly once
        assert not video_module.build_audio_references(None)
        video_module._AUDIO_MEDIA_ID_CACHE.clear()  # pylint: disable=protected-access

    def test_build_audio_references_audio_budget(self, tmp_path, monkeypatch, caplog) -> None:
        """Provider audio limits: each clip <= 30 s, both clips together <= 30 s
        (live 400017 with two ~19 s clips). Violations log a warning with the
        measured durations and the references are still sent - the provider's
        verdict is final, nothing is truncated or refused up front."""
        import logging

        sound = tmp_path / "seg.mp3"
        sound.write_bytes(b"seg")
        vocals = tmp_path / "vocals.mp3"
        vocals.write_bytes(b"voc")
        video_module._AUDIO_MEDIA_ID_CACHE.clear()  # pylint: disable=protected-access
        lengths = {str(sound): 19.2, str(vocals): 19.3}

        class FakeUploader:
            def upload_media_file(self, path: str) -> int:
                return 77

        monkeypatch.setattr(video_module, "_UPLOADER", FakeUploader())
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda p: lengths[str(p)])
        # two ~19 s clips: 38.5 s > 30 s -> warn naming both durations, still send
        with caplog.at_level(logging.WARNING, logger="socials"):
            refs = video_module.build_audio_references(sound, vocals)
        assert any("38.5s" in record.getMessage() for record in caplog.records)
        assert [(r["ref_name"], r["audio_media_id"]) for r in refs] == [
            ("sound", 77),
            ("vocals", 77),
        ]
        # a single clip over the per-clip limit warns too but still uploads
        lengths[str(sound)] = 35.0
        with caplog.at_level(logging.WARNING, logger="socials"):
            refs = video_module.build_audio_references(sound, None)
        assert any("reference='sound' duration=35.0s" in record.getMessage() for record in caplog.records)
        assert [r["ref_name"] for r in refs] == ["sound"]
        # both fitting under the total: both sent, no warning
        lengths[str(sound)] = 12.0
        lengths[str(vocals)] = 9.8
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="socials"):
            refs = video_module.build_audio_references(sound, vocals)
        assert [(r["ref_name"], r["audio_media_id"]) for r in refs] == [
            ("sound", 77),
            ("vocals", 77),
        ]
        assert not [r for r in caplog.records if "audio references total" in r.getMessage()]
        video_module._AUDIO_MEDIA_ID_CACHE.clear()  # pylint: disable=protected-access

    def test_episode_vocals_clip_reuses_fresh_cut(self, tmp_path, monkeypatch) -> None:
        stem = tmp_path / "song-vocals.mp3"
        stem.write_bytes(b"stem")
        # the cut window is part of the cache name (re-analyzed timings must
        # not silently reuse the old slice)
        clip = tmp_path / "song-vocals-e01-12.50-45.00.mp3"
        clip.write_bytes(b"stale")
        cuts: list[list[str]] = []

        monkeypatch.setattr(video_module.ffmpeg_tools, "ensure_available", lambda: "ffmpeg")

        # summary/quiet mirror ffmpeg.run's signature and are called by keyword
        # pylint: disable-next=unused-argument
        def fake_run(args: list[str], summary: str | None = None, quiet: bool = False) -> str:
            cuts.append(args)
            Path(str(args[-1])).write_bytes(b"cut")  # emulate ffmpeg's output
            return str(args[-1])

        monkeypatch.setattr(video_module.ffmpeg_tools, "run", fake_run)
        # stale clip (older than the stem) -> cut is re-run across the
        # episode's full span (-ss start -to end), never a guessed length
        import os

        os.utime(clip, (0, stem.stat().st_mtime - 10))
        out = video_module.episode_vocals_clip(stem, "e01", 12.5, 45.0, tmp_path)
        assert out == clip
        assert len(cuts) == 1
        assert cuts[0][cuts[0].index("-ss") + 1] == "12.50"
        assert cuts[0][cuts[0].index("-to") + 1] == "45.00"
        # fresh clip (newer than the stem) -> reused without ffmpeg
        out2 = video_module.episode_vocals_clip(stem, "e01", 12.5, 45.0, tmp_path)
        assert out2 == clip
        assert len(cuts) == 1

    def test_submit_includes_audio_references(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "char.png"
        image.write_bytes(b"\x89PNG-fake")
        segment = tmp_path / "seg.mp3"
        segment.write_bytes(b"ID3-fake")
        monkeypatch.setattr(video_module, "_AUDIO_MEDIA_ID_CACHE", {str(segment): 31})
        monkeypatch.setattr(video_module, "_UPLOADER", object())  # unused: cached id
        # a short segment passes the provider's 30 s audio budget
        monkeypatch.setattr(video_module.ffmpeg_tools, "probe_duration", lambda p: 12.0)
        adapter = FakeBusyAdapter([])
        video_module.submit_episode(
            adapter,
            SubmitCfg(),
            "prompt",
            image,
            duration=10,
            quality="1080p",
            ref_audio=segment,
        )
        # audio refs travel as submit kwargs, not inside image_references
        assert adapter.calls[0] == [
            {
                "type": "subject",
                "ref_name": "character",
                "image_url": video_module.llm_tools.image_data_uri(image),
            }
        ]


class TestFindVocalsStem:
    def test_exact_stem_wins_over_alphabetical_glob(self, tmp_path):
        # an older song's stem sorts first alphabetically but must lose
        (tmp_path / "aaa-old-song-vocals.mp3").write_bytes(b"old")
        (tmp_path / "zzz-current-vocals.mp3").write_bytes(b"new")
        found = video_module.find_vocals_stem({"asr": tmp_path}, "zzz-current")
        assert found is not None
        assert found.name == "zzz-current-vocals.mp3"

    def test_exact_stem_wav(self, tmp_path):
        (tmp_path / "bbb-vocals.wav").write_bytes(b"wav")
        found = video_module.find_vocals_stem({"asr": tmp_path}, "bbb")
        assert found is not None
        assert found.name == "bbb-vocals.wav"

    def test_fallback_to_any_stem(self, tmp_path):
        (tmp_path / "aaa-any-vocals.mp3").write_bytes(b"any")
        found = video_module.find_vocals_stem({"asr": tmp_path}, "missing")
        assert found is not None
        assert found.name == "aaa-any-vocals.mp3"

    def test_no_stems(self, tmp_path):
        assert video_module.find_vocals_stem({"asr": tmp_path}, "nope") is None

    def test_preferred_stem_missing_prefers_mp3_over_any_wav(self, tmp_path):
        (tmp_path / "aaa-any-vocals.wav").write_bytes(b"wav")
        # no exact match: glob order still applies (mp3 before wav)
        (tmp_path / "any-vocals.mp3").write_bytes(b"mp3")
        found = video_module.find_vocals_stem({"asr": tmp_path}, "")
        assert found is not None
        assert found.name == "any-vocals.mp3"


class TestBuildPromptModes:
    def test_story_prompt_carries_story_context_not_a_song_line(self):
        from app import config as config_module

        cfg = config_module.SeasonConfig(season="s01", mode="story", arc_style="serialized")
        text = caption_module.build_prompt(cfg, {"name": "Ann"}, "the body")
        assert "Song:" not in text
        assert "Story mode" in text
        assert "serialized" in text
        assert "Character: Ann." in text

    def test_audio_prompt_keeps_the_song_line(self):
        from app import config as config_module

        cfg = config_module.SeasonConfig(season="s01", song="mysong")
        text = caption_module.build_prompt(cfg, {"name": "Ann"}, "the body")
        assert "Song: mysong." in text
        assert "Story mode" not in text
        assert "Character: Ann." in text


class TestPromptBody:
    def test_uses_prompts_separator(self, tmp_path):
        prompt = tmp_path / "s01-e01.txt"
        prompt.write_text(f"header: x\n{BODY_SEP}body text", encoding="utf-8")
        assert caption_module.prompt_body(prompt) == "body text"

    def test_missing_separator_raises(self, tmp_path):
        prompt = tmp_path / "s01-e01.txt"
        prompt.write_text("no separator here", encoding="utf-8")
        with pytest.raises(ValueError, match=r"no body separator"):
            caption_module.prompt_body(prompt)


def _fresh_caption(*_args: object, **_kwargs: object) -> str:
    return "fresh caption"


class TestCaptionStaleness:
    """Captions regenerate when the episode prompt changes (sha sidecar)."""

    @staticmethod
    def _season(tmp_path: Path) -> None:
        (tmp_path / "acc" / "s01").mkdir(parents=True)
        (tmp_path / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
        season_root = tmp_path / "acc" / "s01"
        (season_root / "config.json").write_text(json.dumps({"version": 1, "song_file": "song.mp3"}), encoding="utf-8")
        (season_root / "audio" / "analysis").mkdir(parents=True)
        (season_root / "audio" / "analysis" / "episodes.json").write_text(
            json.dumps({"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15}]}),
            encoding="utf-8",
        )

    def _setup(self, tmp_path, text: str = "old prompt") -> Path:
        self._season(tmp_path)
        prompt = tmp_path / "acc" / "s01" / "prompt" / "s01-e01.txt"
        prompt.parent.mkdir(parents=True)
        prompt.write_text(f"series: x\n{BODY_SEP}{text}", encoding="utf-8")
        (prompt.parent / "s01-e01.caption.txt").write_text("cached caption", encoding="utf-8")
        return prompt

    def test_matching_sidecar_skips(self, tmp_path, monkeypatch):
        from app.video import prompt_sha256

        prompt = self._setup(tmp_path)
        caption_module.caption_sha_path(prompt.parent, "s01", "e01").write_text(prompt_sha256(prompt), encoding="utf-8")

        # chat would regenerate; it must not be called
        def _boom(*_args: object, **_kwargs: object) -> str:
            raise AssertionError("chat must not run for a matching sidecar")

        monkeypatch.setattr(caption_module.llm_tools, "chat", _boom)
        # the only episode was reused: EXIT_REUSED
        assert caption_module.captions(tmp_path, "acc", "s01", force=False) == caption_module.config.EXIT_REUSED
        assert "cached" in (prompt.parent / "s01-e01.caption.txt").read_text(encoding="utf-8")

    def test_stale_sidecar_regenerates(self, tmp_path, monkeypatch):
        from app.video import prompt_sha256

        prompt = self._setup(tmp_path)
        caption_module.caption_sha_path(prompt.parent, "s01", "e01").write_text(prompt_sha256(prompt), encoding="utf-8")
        # regenerate the prompt in place: the cached caption is now stale
        prompt.write_text(f"series: x\n{BODY_SEP}new prompt", encoding="utf-8")
        monkeypatch.setattr(caption_module.llm_tools, "chat", _fresh_caption)
        assert caption_module.captions(tmp_path, "acc", "s01", force=False) == 0
        assert "fresh caption" in (prompt.parent / "s01-e01.caption.txt").read_text(encoding="utf-8")
        # the sidecar now records the new prompt's sha
        assert caption_module.caption_sha_path(prompt.parent, "s01", "e01").read_text(encoding="utf-8").strip() == prompt_sha256(prompt)

    def test_no_sidecar_keeps_legacy_caption(self, tmp_path, monkeypatch):
        # an old caption without a recorded sha is not provably stale: keep it
        self._setup(tmp_path)

        def _boom(*_args: object, **_kwargs: object) -> str:
            raise AssertionError("chat must not run without a sidecar")

        monkeypatch.setattr(caption_module.llm_tools, "chat", _boom)
        # the only episode was reused: EXIT_REUSED
        assert caption_module.captions(tmp_path, "acc", "s01", force=False) == caption_module.config.EXIT_REUSED

    def test_llm_failure_isolated(self, tmp_path, monkeypatch):
        self._setup(tmp_path)

        def _boom(*_args: object, **_kwargs: object) -> str:
            from app import llm as llm_tools

            raise llm_tools.LlmError("boom")

        monkeypatch.setattr(caption_module.llm_tools, "chat", _boom)
        # force: the setup leaves a cached caption, which would skip the call
        assert caption_module.captions(tmp_path, "acc", "s01", force=True) == 1
