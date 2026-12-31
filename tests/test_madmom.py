"""Unit tests for app/madmom.py and the beat-grid snapping in app/analyze.py."""

# the fake analysis stubs mirror the real call signature (keyword arguments)
# without using every one of them
# pylint: disable=unused-argument

from __future__ import annotations

import logging

import pytest
from app.analyze import (
    SNAP_TOLERANCE,
    _beat_snap,
    load_madmom_beats,
    snap_to_beats,
)
from app.madmom import (
    SONG_SHA_NAME,
    validate_madmom_result,
)


def test_import_analysis_dedupes_submodule_logging():
    """The submodule logger ('aiventra') must not render records a second
    time: under `serve` it inherited socials' handlers via the root logger on
    top of its own import-time console handler, doubling every analysis line."""
    from app import madmom
    from app.logger import log

    analysis = madmom._import_analysis()  # pylint: disable=protected-access
    sub_log = logging.getLogger("aiventra")
    assert analysis is not None
    assert sub_log.handlers is log.handlers  # shared list, app format only
    assert not sub_log.propagate  # no second emission via root


def _grid(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "version": 1,
        "song": "song.mp3",
        "bpm": 120.0,
        "time_signature": "4/4",
        "beats_per_bar": 4,
        "bar_length_sec": 2.0,
        "beats": [0.5, 1.0, 1.5, 2.0, 2.5, 3.0],
        "beat_positions": [1, 2, 3, 4, 5, 6],
        "downbeats": [0.5, 2.5],
        "energy_momentary": {"times": [], "values": []},
        "energy_per_beat": [],
        "drop_time_sec": None,
        "drop_strength": None,
        "elapsed": 1.0,
    }
    base.update(overrides)
    return base


class TestValidateResult:
    def test_valid(self):
        data = validate_madmom_result(_grid())
        assert data["bpm"] == 120.0

    def test_missing_key(self):
        grid = _grid()
        del grid["bpm"]
        with pytest.raises(ValueError, match="missing 'bpm'"):
            validate_madmom_result(grid)

    def test_bad_bpm(self):
        with pytest.raises(ValueError, match="bpm"):
            validate_madmom_result(_grid(bpm=500.0))
        with pytest.raises(ValueError, match="bpm"):
            validate_madmom_result(_grid(bpm="slow"))

    def test_bad_beats_per_bar(self):
        with pytest.raises(ValueError, match="beats_per_bar"):
            validate_madmom_result(_grid(beats_per_bar=0))
        with pytest.raises(ValueError, match="beats_per_bar"):
            validate_madmom_result(_grid(beats_per_bar=True))

    def test_empty_beats(self):
        with pytest.raises(ValueError, match="beats"):
            validate_madmom_result(_grid(beats=[]))

    def test_mixed_type_beats_rejected(self):
        # the old filter-based check let a mixed grid through and crashed
        # float() downstream when consumers parsed the beats
        with pytest.raises(ValueError, match="beats"):
            validate_madmom_result(_grid(beats=[0.5, "1.0"]))
        with pytest.raises(ValueError, match="downbeats"):
            validate_madmom_result(_grid(downbeats=[0.5, True]))

    def test_bad_bar_length(self):
        with pytest.raises(ValueError, match="bar_length_sec"):
            validate_madmom_result(_grid(bar_length_sec=0.0))

    def test_not_object(self):
        with pytest.raises(ValueError, match="JSON object"):
            validate_madmom_result([])


class TestSnapToBeats:
    def test_snaps_to_nearest_beat(self):
        target = 10.0
        # window is +/- SNAP_TOLERANCE * target
        beats = [9.9, 10.4, 20.0]
        spans = [(10.1, 20.1)]
        result, snaps = snap_to_beats(spans, target, beats, [], use_bars=False)
        assert snaps == 1
        # 9.9 is 0.2 away, 10.4 is 0.3 away -> nearest wins
        assert result[0][0] == 9.9

    def test_out_of_window_untouched(self):
        beats = [float(10 + SNAP_TOLERANCE * 10.0 * 2)]  # way outside the window
        spans = [(10.0, 20.0)]
        result, snaps = snap_to_beats(spans, 10.0, beats, [], use_bars=False)
        assert snaps == 0
        assert result == spans

    def test_duration_tolerance_guard(self):
        target = 10.0
        # a candidate that would push the previous span outside +/-50% is skipped
        beats = [4.0]  # end-candidate = 20.0 - 4.0 = 16.0 > 1.5 * 10
        spans = [(5.5, 20.0)]
        _snapped, snaps = snap_to_beats(spans, target, beats, [], use_bars=False)
        assert snaps == 0

    def test_mono_increasing_and_no_overlap(self):
        target = 10.0
        beats = [9.8, 19.9, 30.05]
        spans = [(10.0, 20.0), (20.0, 30.0), (30.0, 40.0)]
        result, snaps = snap_to_beats(spans, target, beats, [], use_bars=False)
        # starts land on beats; must not go backwards or overlap
        for index in range(1, len(result)):
            prev = result[index - 1]
            assert result[index][0] > prev[1] or result[index][0] > prev[0]
        assert snaps >= 1

    def test_bars_preferred_when_requested(self):
        target = 10.0
        beats = [10.05]
        bars = [10.2]
        spans = [(10.0, 20.0)]
        result, snaps = snap_to_beats(spans, target, beats, bars, use_bars=True)
        assert snaps == 1
        assert result[0][0] == 10.2

    def test_empty_grid_noop(self):
        spans = [(10.0, 20.0)]
        result, snaps = snap_to_beats(spans, 10.0, [], [], use_bars=False)
        assert snaps == 0
        assert result == spans


class _FakeCfg:
    episode_duration = 15.0


class TestBeatSnap:
    def test_fallback_to_beats_when_bars_implausible(self):
        # bar length wildly inconsistent with bpm -> beats grid used
        grid = _grid(bpm=120.0, beats_per_bar=4, bar_length_sec=9.0)
        spans = [(15.0, 30.0)]
        beats = [15.1]
        bars = [15.2]
        grid["beats"] = beats
        grid["downbeats"] = bars
        result = _beat_snap(_FakeCfg(), spans, grid)
        # expected bar = 60/120*4 = 2.0; measured 9.0 -> not usable_bars
        assert result[0][0] == 15.1

    def test_bars_used_when_plausible(self):
        grid = _grid(bpm=120.0, beats_per_bar=4, bar_length_sec=2.0)
        # beats every 0.5s, downbeat every 2s: sane downbeat/beat ratio
        grid["beats"] = [15.0 + 0.5 * i for i in range(12)]
        grid["downbeats"] = [15.0 + 2.0 * i for i in range(5)]
        snaps_span = [(14.98, 30.03)]  # nearest bar 15.0 is 0.02 away, within window
        result = _beat_snap(_FakeCfg(), snaps_span, grid)
        assert result[0][0] == 15.0


class TestRunAnalysisMissingPositions:
    """Regression: the comprehensive analysis produced a beat_grid WITHOUT
    an all_beat_positions key, and building the artifact crashed with
    TypeError: 'NoneType' object is not iterable right after drop detection."""

    def test_casts_tolerate_none(self):
        from app.madmom import _as_float_list, _as_int_list

        assert _as_float_list(None) == []
        assert _as_int_list(None) == []

    def test_artifact_built_without_positions(self, tmp_path, monkeypatch):
        import numpy as np
        from app import madmom

        class _FakeAnalysis:
            @staticmethod
            def load_audio(_path):
                return np.zeros(100, dtype=np.float32), 22050

            @staticmethod
            def run_comprehensive_analysis(_audio, sample_rate=0):
                return {
                    "beat_grid": {
                        "beats_per_bar": 4,
                        "bar_length_sec": 2.0,
                        "all_beats": [0.5, 1.0, 1.5, 2.0],
                        "downbeats": [0.5, 1.5],
                        # NOTE: no all_beat_positions key (the crash shape)
                    },
                    "metadata": {"bpm": 120.0, "time_signature": "4/4"},
                    "energy": {"energy_momentary": {"times": [], "values": []}, "energy_per_beat": []},
                }

            @staticmethod
            def detect_drop_rms_flux(_audio, sample_rate=0):
                return (1.0, 0.5)

        monkeypatch.setattr(madmom, "_import_analysis", lambda: _FakeAnalysis)
        song = tmp_path / "song.mp3"
        song.write_bytes(b"audio")
        artifact = madmom.run_analysis(song)
        assert artifact["beat_positions"] == []
        assert artifact["beats"] == [0.5, 1.0, 1.5, 2.0]
        validate_madmom_result(artifact)


class TestLoadBeats:
    def test_missing_artifact_fallback(self, tmp_path):
        analysis_dir = tmp_path / "analysis"
        analysis_dir.mkdir()
        song = tmp_path / "song.mp3"
        song.write_bytes(b"audio")
        assert load_madmom_beats({"analysis": analysis_dir}, song) == {}

    def test_stale_sha_fallback(self, tmp_path):
        import json

        from app.madmom import song_sha

        analysis_dir = tmp_path / "analysis"
        analysis_dir.mkdir()
        song = tmp_path / "song.mp3"
        song.write_bytes(b"audio")
        (analysis_dir / SONG_SHA_NAME).write_text("stale-sha\n", encoding="utf-8")
        (analysis_dir / "madmom.json").write_text(json.dumps(_grid()), encoding="utf-8")
        assert song_sha(song) != "stale-sha"
        assert load_madmom_beats({"analysis": analysis_dir}, song) == {}


class TestLoadFreshArtifact:
    """The prompt-stage merge gate: only trust an artifact whose recorded
    song sha still matches the season's song."""

    def _write(self, tmp_path, song_bytes: bytes, sha: str | None):
        import json

        analysis = tmp_path / "analysis"
        analysis.mkdir()
        song = tmp_path / "song.mp3"
        song.write_bytes(song_bytes)
        (analysis / "madmom.json").write_text(json.dumps(_grid()), encoding="utf-8")
        if sha is not None:
            (analysis / SONG_SHA_NAME).write_text(sha + "\n", encoding="utf-8")
        return analysis / "madmom.json", song

    def test_fresh_when_sha_matches(self, tmp_path):
        from app.madmom import load_fresh_artifact, song_sha

        path, song = self._write(tmp_path, b"audio", None)
        (path.parent / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
        data = load_fresh_artifact(path, song)
        assert data is not None and data["bpm"] == 120.0

    def test_stale_song_ignored(self, tmp_path):
        from app.madmom import load_fresh_artifact

        path, song = self._write(tmp_path, b"audio", "older-song-sha")
        assert load_fresh_artifact(path, song) is None

    def test_missing_sha_sidecar_ignored(self, tmp_path):
        from app.madmom import load_fresh_artifact

        path, song = self._write(tmp_path, b"audio", None)
        assert load_fresh_artifact(path, song) is None

    def test_missing_song_ignored(self, tmp_path):
        from app.madmom import load_fresh_artifact

        path, song = self._write(tmp_path, b"audio", "some-sha")
        song.unlink()
        assert load_fresh_artifact(path, song) is None

    def test_corrupt_artifact_ignored(self, tmp_path):
        from app.madmom import load_fresh_artifact, song_sha

        path, song = self._write(tmp_path, b"audio", None)
        (path.parent / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
        path.write_text("{not json", encoding="utf-8")
        assert load_fresh_artifact(path, song) is None

    def test_artifact_own_sha_wins_over_the_shared_sidecar(self, tmp_path):
        """The sidecar is shared with the analyze workflow, which rewrites it
        for its own insights.json after a song swap. An artifact that carries
        its own song_sha256 must stay stale instead of being re-certified by a
        sidecar written for a different song."""
        import json

        from app.madmom import load_fresh_artifact, song_sha

        analysis = tmp_path / "analysis"
        analysis.mkdir()
        song = tmp_path / "song.mp3"
        song.write_bytes(b"new-song")
        other = tmp_path / "other.mp3"
        other.write_bytes(b"old-song")
        (analysis / "madmom.json").write_text(json.dumps(_grid(song_sha256=song_sha(other))), encoding="utf-8")
        # analyze re-certified the sidecar for the NEW song
        (analysis / SONG_SHA_NAME).write_text(song_sha(song) + "\n", encoding="utf-8")
        assert load_fresh_artifact(analysis / "madmom.json", song) is None
