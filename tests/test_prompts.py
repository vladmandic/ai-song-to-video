"""Unit tests for app/prompts.py pure logic (docs/PLAN-3.md step 10)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest
from app.prompts import (
    BODY_SEP,
    extract_lyric_hints,
    parse_timecode_seconds,
    render_prompt,
    split_prompt,
    validate_sequences,
    verify_prompt,
)


@dataclass
class FakeCfg:
    account: str = "testacc"
    season: str = "s01"
    provider: str = "pixverse"
    provider_model: str = "v7"


def _seq(start: float, end: float, text: str = "shot") -> dict[str, object]:
    return {"start": start, "end": end, "prompt": text}


class TestValidateSequences:
    def test_valid(self):
        seqs = validate_sequences({"sequences": [_seq(0, 5), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)
        assert len(seqs) == 3
        assert seqs[0]["prompt"] == "shot"

    def test_wrong_count(self):
        with pytest.raises(ValueError, match="expected 3-5 sequences"):
            validate_sequences({"sequences": [_seq(0, 5), _seq(5, 10)]}, 0.0, 15.0)
        with pytest.raises(ValueError, match="expected 3-5 sequences"):
            too_many = [_seq(3 * i, 3 * i + 3) for i in range(6)]
            validate_sequences({"sequences": too_many}, 0.0, 18.0)

    def test_overlap(self):
        with pytest.raises(ValueError, match="overlap"):
            validate_sequences({"sequences": [_seq(0, 6), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)

    def test_out_of_bounds(self):
        with pytest.raises(ValueError, match="outside episode span"):
            validate_sequences({"sequences": [_seq(-1, 5), _seq(5, 10), _seq(10, 16)]}, 0.0, 15.0)

    def test_clamped_into_span(self):
        # tolerance of 0.25s allows small overshoot; values clamp into span
        seqs = validate_sequences(
            {"sequences": [_seq(-0.1, 5), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0
        )
        assert seqs[0]["start"] == 0.0

    def test_missing_prompt(self):
        with pytest.raises(ValueError, match="prompt"):
            validate_sequences(
                {"sequences": [{"start": 0, "end": 5}, _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0
            )

    def test_not_object(self):
        with pytest.raises(ValueError, match="object"):
            validate_sequences([_seq(0, 5)], 0.0, 15.0)


class TestTimecode:
    def test_parse(self):
        assert parse_timecode_seconds("000000") == 0.0
        assert parse_timecode_seconds("000203") == 123.0
        assert parse_timecode_seconds("010000") == 3600.0
        assert parse_timecode_seconds("000203.45") == 123.45

    def test_invalid(self):
        with pytest.raises(ValueError, match="invalid timecode"):
            parse_timecode_seconds("123")


class TestLyricHints:
    def test_list_entries_overlap_only(self):
        aligned = {
            "timestamps": [
                [152.0, 155.0, "hello"],
                [160.0, 162.0, "world"],
                [140.0, 150.0, "before"],
                [200.0, 201.0, "after"],
            ]
        }
        hints = extract_lyric_hints(aligned, 151.0, 166.0)
        assert hints == [(152.0, 155.0, "hello"), (160.0, 162.0, "world")]

    def test_dict_entries(self):
        aligned = {"timestamps": [{"start": 152.0, "end": 154.0, "text": "hey"}]}
        assert extract_lyric_hints(aligned, 151.0, 166.0) == [(152.0, 154.0, "hey")]

    def test_empty_and_garbage(self):
        assert extract_lyric_hints({}, 0.0, 10.0) == []
        assert extract_lyric_hints({"timestamps": [42, None]}, 0.0, 10.0) == []


class TestRenderAndVerify:
    def _render(self, hints=None):
        seqs = [
            _seq(151.0, 156.0, "a"),
            _seq(156.0, 161.0, "@character b"),
            _seq(161.0, 166.0, "c"),
        ]
        return render_prompt(
            "testacc",
            "s01",
            "e01",
            "e01-000231-000246.mp3",
            151.0,
            166.0,
            FakeCfg(),
            seqs,
            hints or [],
        )

    def test_header_and_body_roundtrip(self):
        text = self._render()
        header, body = split_prompt(text)
        assert header["account"] == "testacc"
        assert header["season"] == "s01"
        assert header["episode"] == "e01"
        assert header["span"] == "000231.00-000246.00"
        assert header["provider"] == "pixverse"
        assert "@character b" in body
        assert body in text

    def test_verify_ok(self):
        header = verify_prompt(self._render())
        assert header["episode"] == "e01"

    def test_verify_detects_tamper(self):
        text = self._render()
        head, _, body = text.partition(BODY_SEP)
        tampered = head + BODY_SEP + body.replace("@character b", "@character c")
        with pytest.raises(ValueError, match="sha256 mismatch"):
            verify_prompt(tampered)

    def test_verify_missing_self_check(self):
        text = self._render()
        head, _, body = text.partition(BODY_SEP)
        lines = [line for line in head.splitlines() if not line.startswith("sha256:")]
        with pytest.raises(ValueError, match="self-check"):
            verify_prompt("\n".join(lines) + BODY_SEP + body)

    def test_sha_self_check_matches_body(self):
        text = self._render()
        _, body = split_prompt(text)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        assert f"sha256: {digest}" in text

    def test_lyrics_hint_section(self):
        text = self._render(hints=[(152.0, 154.0, "hey")])
        assert "Lyric cues" in text
        assert "(000232.00) hey" in text


class TestRefAudioPrompt:
    """ref_audio=True adds @sound steering to the user prompt (LLM-facing)."""

    def _episode(self) -> dict[str, object]:
        return {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"}

    def _user_prompt(self, ref_audio: bool) -> str:
        from app.prompts import _build_user_prompt

        @dataclass
        class ThemedCfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            theme: str = ""
            song: str = "test-song"

        return _build_user_prompt(
            ThemedCfg(),
            {"genre": "pop"},
            self._episode(),
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            ref_audio=ref_audio,
        )

    def test_ref_audio_mentions_sound_token(self):
        prompt = self._user_prompt(True)
        assert "@sound" in prompt
        assert "reference audio named @sound" in prompt

    def test_no_ref_audio_no_sound_token(self):
        prompt = self._user_prompt(False)
        assert "@sound" not in prompt
        assert "@character" in prompt  # the character rule always stays
