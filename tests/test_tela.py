"""Unit tests for the tela local-render backend (docs/PLAN-10.md)."""

# the serve-mode tests drive the private job poll loop directly, and their
# fake subprocess/job stubs ignore signature arguments on purpose
# pylint: disable=protected-access,unused-argument

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from app import tela
from app.config import ConfigError, SeasonConfig, _validate_season_fields
from app.prompts import BODY_SEP


def _cfg(**overrides) -> SeasonConfig:
    return SeasonConfig(account="acc", season="s01", **overrides)


class TestCalcFrames:
    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [
            (5.0, 124),  # the docs' example: 120 needed -> n=7 (107 is too short)
            (15.0, 362),  # 360 needed -> n=21
            (3.0, 73),  # 72 needed -> n=4
            (0.05, 22),  # anything under one stride still gets n=1
        ],
    )
    def test_frames(self, seconds, expected):
        assert tela.calc_frames(seconds) == expected

    def test_formula_holds(self):
        # every result covers the 24 fps target and is exactly 17*n + 5
        for seconds in (1.0, 5.0, 9.7, 15.0, 30.0, 60.0):
            frames = tela.calc_frames(seconds)
            assert frames >= 24 * seconds
            assert (frames - tela.FRAMES_OFFSET) % tela.FRAMES_STRIDE == 0
            # one stride less would NOT cover the target
            assert frames - tela.FRAMES_STRIDE < 24 * seconds


class TestPreviewSize:
    def test_halved_even(self):
        assert tela.preview_size(1312, 736) == (656, 368)

    def test_floor_64(self):
        assert tela.preview_size(96, 100) == (64, 64)


class TestBuildRenderCommand:
    def test_defaults_match_spec(self):
        cmd = tela.build_render_command(
            _cfg(),
            Path("/p/s01-e01.render.txt"),
            Path("/p/image/char-x.jpg"),
            Path("/p/video/raw/s01-e01.mp4"),
            15.0,
        )
        assert cmd[:2] == ["tela", "render"]
        joined = dict(zip(cmd[2::2], cmd[3::2], strict=False))
        assert cmd.count("--quant") == 3  # zipped map would keep only the last
        assert joined["--models"] == "/mnt/models/tela"
        assert joined["--checkpoint"] == "minimax-h3_singularity_ref2va_v3_pruned_int8.safetensors"
        assert joined["--lora"] == "dmad_minimax_h3_4step_lora_critic_comfyui.safetensors:0.8:fold"
        assert joined["--spark"] == "on"
        assert joined["--steps"] == "8"
        assert joined["--size"] == "1024x768"
        assert "--upscaler" not in cmd  # off by default
        assert joined["--frames"] == "362"
        assert joined["--ref"] == "/p/image/char-x.jpg"
        assert joined["--prompt"] == "@/p/s01-e01.render.txt"
        assert cmd[-2:] == ["-o", "/p/video/raw/s01-e01.mp4"]
        # fixed flags carried verbatim
        assert ("--sampler", "er_sde") in itertools.pairwise(cmd)
        assert ("--video-codec", "h264_nvenc") in itertools.pairwise(cmd)
        assert ("--seed", "-1") in itertools.pairwise(cmd)

    def test_upscaler_and_spark_off(self):
        cmd = tela.build_render_command(
            _cfg(tela_upscaler=True, tela_spark=False),
            Path("prompt.txt"),
            Path("char.jpg"),
            Path("out.mp4"),
            5.0,
        )
        pairs = list(itertools.pairwise(cmd))
        assert ("--upscaler", "relayvsr:x2:detail=0.5:interval=12") in pairs
        assert ("--spark", "off") in pairs

    def test_preview_halves_size(self):
        cmd = tela.build_render_command(_cfg(), Path("p.txt"), Path("c.jpg"), Path("o.mp4"), 15.0, preview=True)
        pairs = list(itertools.pairwise(cmd))
        assert ("--size", "512x384") in pairs

    def test_extra_args_appended_last(self):
        cmd = tela.build_render_command(
            _cfg(tela_extra_args="--foo bar --baz"),
            Path("p.txt"),
            Path("c.jpg"),
            Path("o.mp4"),
            15.0,
        )
        assert cmd[-3:] == ["--foo", "bar", "--baz"]


class TestBuildServeCommand:
    def test_defaults_match_spec(self):
        cmd = tela.build_serve_command(_cfg(), "127.0.0.1", 8765)
        assert cmd[:2] == ["tela", "serve"]
        joined = dict(zip(cmd[2::2], cmd[3::2], strict=False))
        assert joined["--listen"] == "127.0.0.1:8765"
        assert joined["--models"] == "/mnt/models/tela"
        assert joined["--checkpoint"] == "minimax-h3_singularity_ref2va_v3_pruned_int8.safetensors"
        assert joined["--lora"] == "dmad_minimax_h3_4step_lora_critic_comfyui.safetensors:0.8:fold"
        assert joined["--text-encoder"] == "qwen3vl_32b_minimax_h3_int8_convrot.safetensors"
        assert joined["--spark"] == "on"
        assert joined["--steps"] == "8"
        assert "--size" not in cmd  # per-job, not a server default
        assert "--frames" not in cmd
        assert "--upscaler" not in cmd  # off by default
        # the render pipeline defaults ride on the daemon
        assert ("--sampler", "er_sde") in itertools.pairwise(cmd)
        assert ("--quant", "dit=int8") in itertools.pairwise(cmd)
        assert ("--video-codec", "h264_nvenc") in itertools.pairwise(cmd)
        assert ("--encode-cache", "on") in itertools.pairwise(cmd)

    def test_upscaler_and_spark_off(self):
        cmd = tela.build_serve_command(_cfg(tela_upscaler=True, tela_spark=False), "h", 1)
        pairs = list(itertools.pairwise(cmd))
        assert ("--upscaler", tela.UPSCALER_SPEC) in pairs
        assert ("--spark", "off") in pairs

    def test_extra_args_appended_last(self):
        cmd = tela.build_serve_command(_cfg(tela_extra_args="--key v"), "h", 1)
        assert cmd[-2:] == ["--key", "v"]


class TestBuildJobPayload:
    def test_episode_fields(self, tmp_path):
        image = tmp_path / "char.jpg"
        image.write_bytes(b"\xff\xd8\xff\xd9")
        payload = tela.build_job_payload("a prompt", image, 1312, 736, 362)
        assert payload["prompt"] == "a prompt"
        assert payload["size"] == "1312x736"
        assert payload["frames"] == 362
        assert payload["seed"] == -1
        assert payload["audio"] == "generate"
        assert payload["input_reference"].startswith("data:image/jpeg;base64,")

    def test_image_data_uri(self, tmp_path):
        import base64

        image = tmp_path / "char.png"
        image.write_bytes(b"png-bytes")
        uri = tela.image_data_uri(image)
        assert uri.startswith("data:image/png;base64,")
        assert base64.b64decode(uri.split(",", 1)[1]) == b"png-bytes"


class TestConfigValidation:
    def test_valid_defaults_pass(self):
        _validate_season_fields(Path("config.json"), {})

    def test_default_tela_mode_is_serve(self):
        assert _cfg().tela_mode == "serve"

    def test_bad_backend(self):
        with pytest.raises(ConfigError, match="video_backend"):
            _validate_season_fields(Path("config.json"), {"video_backend": "gpu"})

    def test_bad_tela_mode(self):
        with pytest.raises(ConfigError, match="tela_mode"):
            _validate_season_fields(Path("config.json"), {"tela_mode": "batch"})

    def test_bad_steps_type(self):
        with pytest.raises(ConfigError, match="tela_steps"):
            _validate_season_fields(Path("config.json"), {"tela_steps": "eight"})

    def test_steps_out_of_range(self):
        with pytest.raises(ConfigError, match="outside"):
            _validate_season_fields(Path("config.json"), {"tela_steps": 99})

    def test_spark_must_be_bool(self):
        with pytest.raises(ConfigError, match="tela_spark"):
            _validate_season_fields(Path("config.json"), {"tela_spark": "yes"})

    def test_extra_args_must_be_string(self):
        with pytest.raises(ConfigError, match="tela_extra_args"):
            _validate_season_fields(Path("config.json"), {"tela_extra_args": ["--foo"]})


class TestLocalRerenderIdentity:
    def test_rerender_clears_stale_provider_identity(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from app import config
        from app import video as video_tools

        dirs = config.season_dirs(tmp_path, "acc", "s01")
        for path in dirs.values():
            path.mkdir(parents=True, exist_ok=True)
        cfg = SeasonConfig(account="acc", season="s01", video_backend="local")
        prompt_file = dirs["prompt"] / "s01-e01.txt"
        prompt_file.write_text(f"series: x\n{BODY_SEP}body text", encoding="utf-8")
        # an earlier ONLINE render left provider identity on this episode
        manifest = video_tools.Manifest()
        entry = manifest.entries["e01"] = video_tools.EpisodeEntry(
            id="e01",
            status="completed",
            provider="pixverse",
            request_id="old-id",
            url="https://cdn.example/x.mp4",
            credits=3.0,
            wire_response="s01-e01.response.json",
        )

        def fake_render(cmd, _episode):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"video")

        monkeypatch.setattr(tela, "render", fake_render)
        ok = video_tools.run_local_episode(
            cfg,
            dirs,
            manifest,
            "e01",
            prompt_file,
            dirs["image"] / "char.png",
            episodes=[{"id": "e01", "start": 0.0, "end": 15.0}],
            preview=False,
            force=True,
        )
        assert ok is True
        assert entry.provider == "tela"
        # the stale provider identity is cleared, not sitting beside "tela"
        assert entry.request_id is None
        assert entry.url is None
        assert entry.credits is None
        assert entry.wire_response == ""


class TestServeServer:
    def test_start_reports_early_exit_with_code(self, monkeypatch: pytest.MonkeyPatch):
        """A daemon that dies at boot must raise TelaError with its exit code.

        Regression: close() nulls _proc, so reading the returncode after it
        used to raise AttributeError and mask the real failure.
        """

        class _DeadProc:
            returncode = 3

            def poll(self):
                return 3

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 3

        monkeypatch.setattr(tela.subprocess, "Popen", lambda *args, **kwargs: _DeadProc())
        server = tela.ServeServer(_cfg())
        with pytest.raises(tela.TelaError, match=r"exited early \(code 3\)"):
            server.start()

    def test_wait_for_reports_intra_job_detail(self, monkeypatch: pytest.MonkeyPatch):
        """The serve API's live job percentage must reach the run's progress
        record as an intra-step fraction, tagged with the episode it belongs to
        (tela is the only provider that reports progress inside a job, not just
        per job)."""
        server = tela.ServeServer(_cfg())

        class _Resp:
            status_code = 200

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        responses = iter(
            [
                _Resp({"status": "queued", "progress": 0}),
                _Resp({"status": "in_progress", "progress": 40}),
                _Resp({"status": "in_progress", "progress": 77.5}),
                _Resp({"status": "completed"}),
            ]
        )

        class _Client:
            def get(self, _url):
                return next(responses)

        server._client = _Client()
        monkeypatch.setattr(tela.time, "sleep", lambda _s: None)
        seen: list[tuple[float, str]] = []
        monkeypatch.setattr(tela.progress, "set_detail", lambda fraction, step="": seen.append((fraction, step)))
        server._wait_for("e01", "job1")
        assert seen == [(0.0, "e01"), (0.4, "e01"), (0.775, "e01")]
