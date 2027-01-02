"""Unit tests for app/prompts.py pure logic (docs/PLAN-3.md step 10)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pytest
from app.prompts import (
    BODY_SEP,
    clean_cue_text,
    dedupe_cues,
    extract_lyric_hints,
    parse_timecode_seconds,
    prompt_is_stale,
    render_prompt,
    split_prompt,
    validate_prompt_output,
    validate_sequences,
    verify_prompt,
)


@dataclass
class FakeCfg:
    account: str = "testacc"
    season: str = "s01"
    provider: str = "pixverse"
    provider_model: str = "v7"
    # video backend (docs/PLAN-10.md): "online" keeps the provider header
    video_backend: str = "online"
    tela_checkpoint: str = ""


def _seq(start: float, end: float, text: str = "shot") -> dict[str, object]:
    return {"start": start, "end": end, "prompt": text}


class TestValidateSequences:
    def test_valid(self):
        seqs = validate_sequences({"sequences": [_seq(0, 5), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)
        assert len(seqs) == 3
        assert seqs[0]["prompt"] == "shot"

    def test_count_is_not_enforced(self):
        # the sampled per-episode target is a prompt-side goal, not a ceiling:
        # any non-empty sequence count validates
        assert len(validate_sequences({"sequences": [_seq(0, 15)]}, 0.0, 15.0)) == 1
        many = [_seq(3 * i, 3 * i + 3) for i in range(6)]
        assert len(validate_sequences({"sequences": many}, 0.0, 18.0)) == 6

    def test_empty_rejected(self):
        with pytest.raises(ValueError, match="at least one sequence"):
            validate_sequences({"sequences": []}, 0.0, 15.0)

    def test_overlap(self):
        with pytest.raises(ValueError, match="overlap"):
            validate_sequences({"sequences": [_seq(0, 6), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)

    def test_out_of_bounds(self):
        with pytest.raises(ValueError, match="outside episode span"):
            validate_sequences({"sequences": [_seq(-1, 5), _seq(5, 10), _seq(10, 16)]}, 0.0, 15.0)

    def test_clamped_into_span(self):
        # tolerance of 0.25s allows small overshoot; values clamp into span
        seqs = validate_sequences({"sequences": [_seq(-0.1, 5), _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)
        assert seqs[0]["start"] == 0.0

    def test_missing_prompt(self):
        with pytest.raises(ValueError, match="prompt"):
            validate_sequences({"sequences": [{"start": 0, "end": 5}, _seq(5, 10), _seq(10, 15)]}, 0.0, 15.0)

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

    def test_spanning_cue_is_clamped_to_the_episode(self):
        # a phrase straddling the episode start clamps to clip time 0; one
        # running past the episode end clamps to the clip duration
        aligned = {
            "timestamps": [
                [148.0, 153.0, "early phrase"],
                [163.0, 170.0, "late phrase"],
            ]
        }
        hints = extract_lyric_hints(aligned, 151.0, 166.0, offset=151.0)
        assert hints == [(0.0, 2.0, "early phrase"), (12.0, 15.0, "late phrase")]

    def test_empty_and_garbage(self):
        assert not extract_lyric_hints({}, 0.0, 10.0)
        assert not extract_lyric_hints({"timestamps": [42, None]}, 0.0, 10.0)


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

    def test_local_backend_header_names_tela(self):
        """A local season renders with tela, so the header must not name the provider."""
        cfg = FakeCfg(video_backend="local", tela_checkpoint="my-v7.safetensors")
        seqs = [_seq(151.0, 156.0, "a")]
        text = render_prompt("testacc", "s01", "e01", "e01-000231-000246.mp3", 151.0, 156.0, cfg, seqs, [])
        header, _ = split_prompt(text)
        assert header["provider"] == "tela"
        assert header["model"] == "my-v7.safetensors"

    def test_local_backend_without_a_checkpoint_reports_the_default(self):
        """An empty tela checkpoint means "tela's built-in default", not blank data."""
        cfg = FakeCfg(video_backend="local")
        seqs = [_seq(151.0, 156.0, "a")]
        text = render_prompt("testacc", "s01", "e01", "e01-000231-000246.mp3", 151.0, 156.0, cfg, seqs, [])
        header, _ = split_prompt(text)
        assert header["provider"] == "tela"
        assert header["model"] == "default"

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

    def test_render_body_groups_decided_uses(self):
        from app.prompts import render_body

        seqs = [
            _seq(0.0, 5.0, "a"),
            _seq(5.0, 10.0, "b"),
            _seq(10.0, 15.0, "c"),
        ]
        hints = [(3.0, 5.0, "burn it down"), (9.0, 11.0, "hey hey"), (12.0, 13.0, "ok")]
        body = render_body(seqs, hints, ["lip-sync", "on-screen text", "skip"])
        assert "LIP-SYNC (decided" in body
        assert "(000003.00) burn it down" in body
        assert "ON-SCREEN TEXT (decided" in body
        assert "(000009.00) hey hey" in body
        # skipped cue and imagery header must not appear
        assert "ok" not in body
        assert "IMAGERY CUES" not in body


class TestLyricPlanValidation:
    def test_no_cues_skips_lyrics_field(self):
        from app.prompts import validate_prompt_plan

        seqs = [
            {"start": 0.0, "end": 5.0, "prompt": "a"},
            {"start": 5.0, "end": 10.0, "prompt": "b"},
            {"start": 10.0, "end": 15.0, "prompt": "c"},
        ]
        sequences, uses = validate_prompt_plan({"sequences": seqs}, 0.0, 19.5, 0)
        assert not uses and len(sequences) == 3

    def test_lyrics_count_mismatch_recovers(self):
        from app.prompts import validate_prompt_plan

        seqs = [
            {"start": 0.0, "end": 5.0, "prompt": "a"},
            {"start": 5.0, "end": 10.0, "prompt": "b"},
            {"start": 10.0, "end": 15.0, "prompt": "c"},
        ]
        # short answer -> padded with 'skip'; long answer -> truncated;
        # bare strings accepted alongside {"use": ...} objects
        _, uses = validate_prompt_plan({"sequences": seqs, "lyrics": [{"use": "skip"}]}, 0.0, 19.5, 2)
        assert uses == ["skip", "skip"]
        _, uses = validate_prompt_plan({"sequences": seqs, "lyrics": ["imagery", "skip", "lip-sync"]}, 0.0, 19.5, 2)
        assert uses == ["imagery", "skip"]
        _, uses = validate_prompt_plan({"sequences": seqs, "lyrics": ["skip", {"use": "imagery"}]}, 0.0, 19.5, 2)
        assert uses == ["skip", "imagery"]
        # missing or empty list is still rejected (chat_json retries)
        with pytest.raises(ValueError, match=r"exactly 2 entries"):
            validate_prompt_plan({"sequences": seqs}, 0.0, 19.5, 2)
        with pytest.raises(ValueError, match=r"exactly 2 entries"):
            validate_prompt_plan({"sequences": seqs, "lyrics": []}, 0.0, 19.5, 2)

    def test_unknown_use_rejected_case_insensitive_norm(self):
        from app.prompts import validate_prompt_plan

        seqs = [
            {"start": 0.0, "end": 5.0, "prompt": "a"},
            {"start": 5.0, "end": 10.0, "prompt": "b"},
            {"start": 10.0, "end": 15.0, "prompt": "c"},
        ]
        with pytest.raises(ValueError, match=r"lyrics\[2\]\.use"):
            validate_prompt_plan(
                {
                    "sequences": seqs,
                    "lyrics": [{"use": "Lip-Sync"}, {"use": "captions"}],
                },
                0.0,
                19.5,
                2,
            )
        _, uses = validate_prompt_plan(
            {
                "sequences": seqs,
                "lyrics": [{"use": "On-Screen Text"}, {"use": " SKIP "}],
            },
            0.0,
            19.5,
            2,
        )
        assert uses == ["on-screen text", "skip"]

    def test_on_screen_text_cap_enforced(self):
        from app.prompts import on_screen_text_cap, validate_prompt_plan

        # default share ~1/3, rounded; extremes 0 (forbid) and 100 (allow all)
        assert on_screen_text_cap(0) == 0
        assert on_screen_text_cap(1) == 0
        assert on_screen_text_cap(2) == 1
        assert on_screen_text_cap(6) == 2
        assert on_screen_text_cap(9) == 3
        assert on_screen_text_cap(9, 0) == 0
        assert on_screen_text_cap(9, 100) == 9

        seqs = [
            {"start": 0.0, "end": 5.0, "prompt": "a"},
            {"start": 5.0, "end": 10.0, "prompt": "b"},
            {"start": 10.0, "end": 15.0, "prompt": "c"},
            {"start": 15.0, "end": 19.0, "prompt": "d"},
        ]
        plan = {
            "sequences": seqs,
            # 6 cues, cap 2 -> three text uses must be rejected
            "lyrics": [
                {"use": "on-screen text"},
                {"use": "on-screen text"},
                {"use": "on-screen text"},
                {"use": "lip-sync"},
                {"use": "imagery"},
                {"use": "skip"},
            ],
        }
        with pytest.raises(ValueError, match="at most 2 allowed"):
            validate_prompt_plan(plan, 0.0, 19.5, 6)
        # share=100 disables the quota entirely
        _, uses = validate_prompt_plan(plan, 0.0, 19.5, 6, 100)
        assert uses.count("on-screen text") == 3
        plan["lyrics"][2] = {"use": "imagery"}
        _, uses = validate_prompt_plan(plan, 0.0, 19.5, 6)
        assert uses.count("on-screen text") == 2


class TestTweakRanges:
    """Per-episode tweak ranges: config defaults, run overrides, validation."""

    @dataclass
    class _TweakCfg:
        text_share_min: int = 40
        text_share_max: int = 80
        narrative_share_min: int = 20
        narrative_share_max: int = 50
        cuts_min: int = 2
        cuts_max: int = 6
        character_min: int = 50
        character_max: int = 80

    def test_config_defaults_used(self):
        from app.prompts import resolve_tweak_ranges

        assert resolve_tweak_ranges(None, None, None, None, self._TweakCfg()) == (
            (40, 80),
            (20, 50),
            (2, 6),
            (50, 80),
        )

    def test_run_overrides_win(self):
        from app.prompts import resolve_tweak_ranges

        cfg = self._TweakCfg()
        assert resolve_tweak_ranges((10, 20), (5, 15), (0, 1), (30, 40), cfg) == (
            (10, 20),
            (5, 15),
            (0, 1),
            (30, 40),
        )

    def test_invalid_rejected(self):
        from app.config import ConfigError
        from app.prompts import resolve_tweak_ranges

        cfg = self._TweakCfg()
        with pytest.raises(ConfigError, match="min <= max"):
            resolve_tweak_ranges((80, 40), None, None, None, cfg)
        with pytest.raises(ConfigError, match="min <= max"):
            resolve_tweak_ranges(None, (40, 10), None, None, cfg)
        with pytest.raises(ConfigError, match="min <= max"):
            resolve_tweak_ranges(None, None, (6, 2), None, cfg)
        with pytest.raises(ConfigError, match="0-10"):
            resolve_tweak_ranges(None, None, (0, 11), None, cfg)
        with pytest.raises(ConfigError, match="min <= max"):
            resolve_tweak_ranges(None, None, None, (90, 40), cfg)
        with pytest.raises(ConfigError, match="0-100"):
            resolve_tweak_ranges(None, None, None, (0, 101), cfg)

    def test_baked_tweaks_read_from_guideline(self):
        from app.prompts import baked_tweaks

        ranges = ((40, 80), (20, 50), (2, 6), (50, 80))
        guide = {
            "summary": "s",
            "beats": ["b"],
            "tweaks": {"text_share": 61, "narrative_share": 33, "cuts": 3, "character_pct": 72},
        }
        assert baked_tweaks(guide, "e01", ranges) == {
            "text_share": 61,
            "narrative_share": 33,
            "cuts": 3,
            "character_pct": 72,
        }

    def test_baked_tweaks_pre_narrative_guideline_samples_only_missing(self):
        from app.prompts import baked_tweaks

        ranges = ((40, 40), (30, 30), (2, 2), (65, 65))
        # guides written before the narrative knob: baked values survive, the
        # missing one is sampled from the season range
        guide = {"summary": "s", "tweaks": {"text_share": 61, "cuts": 3, "character_pct": 72}}
        assert baked_tweaks(guide, "e01", ranges) == {
            "text_share": 61,
            "narrative_share": 30,
            "cuts": 3,
            "character_pct": 72,
        }

    def test_baked_tweaks_fallback_samples_ranges(self):
        from app.prompts import baked_tweaks

        ranges = ((10, 10), (25, 25), (2, 2), (65, 65))
        # guides written before the split carry no tweaks: sample in-range
        assert baked_tweaks({"summary": "s"}, "e01", ranges) == {
            "text_share": 10,
            "narrative_share": 25,
            "cuts": 2,
            "character_pct": 65,
        }
        malformed = {"summary": "s", "tweaks": {"text_share": "x"}}
        assert baked_tweaks(malformed, "e01", ranges) == {
            "text_share": 10,
            "narrative_share": 25,
            "cuts": 2,
            "character_pct": 65,
        }

    def test_character_presence_in_user_prompt(self):
        from app.prompts import _build_user_prompt

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            character_pct=65,
        )
        assert "Feature @character in about 65% of the sequences" in prompt

    def test_cuts_target_in_user_prompt(self):
        from app.prompts import _build_user_prompt

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            cuts=6,
        )
        assert "about 7 sequences - about 6 camera cuts" in prompt

    def test_zero_cuts_target(self):
        from app.prompts import _build_user_prompt

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            cuts=0,
        )
        assert "about 1 sequences - about 0 camera cuts" in prompt


class TestDirectorDirectives:
    """Fixed editorial policy reaches every episode-plan call."""

    def _cfg(self):
        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        return Cfg()

    def test_directives_always_in_user_prompt(self):
        from app.prompts import _build_user_prompt

        prompt = _build_user_prompt(
            self._cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        assert "Editorial rules" in prompt
        assert "without the character" in prompt
        assert "faces the camera" in prompt

    def test_on_screen_budget_stated_when_cues_exist(self):
        from app.prompts import _build_user_prompt

        hints = [(i * 2.0, i * 2.0 + 1.0, f"line {i}") for i in range(1, 8)]
        prompt = _build_user_prompt(
            self._cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            hints,
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        assert "On-screen text: exactly 2 of these" in prompt
        assert "spend the full budget" in prompt

    def test_text_share_zero_forbids_and_hundred_allows(self):
        from app.prompts import _build_user_prompt, budget_line

        assert "forbidden on this episode" in budget_line(6, 0)
        assert "no cue may become on-screen text" in budget_line(6, 0)
        full = budget_line(6, 100)
        assert "exactly 6 of these cues may become on-screen text" in full
        assert "spend the full budget" in budget_line(3, 33)

        hints = [(i * 2.0, i * 2.0 + 1.0, f"line {i}") for i in range(1, 5)]
        for share, needle in (
            (0, "forbidden on this episode"),
            (100, "exactly 4 of these cues"),
        ):
            prompt = _build_user_prompt(
                self._cfg(),
                {"genre": "pop"},
                {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
                "dancer",
                None,
                hints,
                {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
                {"summary": "x", "beats": ["b"]},
                text_share=share,
            )
            assert needle in prompt


class TestNarrativeChannel:
    """The narrative-caption channel: its own knob, budget line and caps."""

    def test_count_captions(self):
        from app.prompts import count_captions

        assert count_captions("text 'THE LIGHT ANSWERED TO HER HAND' etched") == 1
        assert count_captions("a song called 'Light' and a shout of 'help'") == 0
        assert count_captions('two "caption phrases here" and "another caption there"') == 2
        assert count_captions("no quotes at all") == 0

    def test_narrative_budget_line(self):
        from app.prompts import narrative_budget_line

        assert "forbidden on this episode" in narrative_budget_line(5, 0)
        line = narrative_budget_line(5, 40)
        assert "at most 2 of the 5 sequence prompts" in line

    def test_narrative_budget_in_user_prompt(self):
        from app.prompts import _build_user_prompt

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            narrative_share=40,
            cuts=4,
        )
        assert "at most 2 of the 5 sequence prompts" in prompt

    def test_episode_summary_caption_cap(self):
        from app.prompts import validate_episode_summary

        beats = [
            "beat one 'THE LIGHT ANSWERED TO HER HAND'",
            "beat two 'WHAT SHE HAD KEPT, SHE COULD LET GO'",
            "beat three 'THE COLOR WENT BACK OUT OF THE WORLD'",
            "beat four wordless",
        ]
        data = {"summary": "s", "beats": beats}
        validate_episode_summary(data)  # no budget: anything goes
        validate_episode_summary(data, narrative_share=100)
        with pytest.raises(ValueError, match="at most 2 allowed"):
            validate_episode_summary(data, narrative_share=50)
        with pytest.raises(ValueError, match="at most 0 allowed"):
            validate_episode_summary(data, narrative_share=10)

    def test_prompt_plan_caption_cap(self):
        from app.prompts import validate_prompt_plan

        plan = {
            "sequences": [
                {"start": 0.0, "end": 5.0, "prompt": "wide shot 'THE LIGHT ANSWERED TO HER HAND'"},
                {"start": 5.0, "end": 10.0, "prompt": "close detail 'WHAT SHE HAD KEPT, SHE COULD LET GO'"},
                {"start": 10.0, "end": 15.0, "prompt": "empty hall, wordless"},
            ]
        }
        validate_prompt_plan(plan, 0.0, 15.0, 0, narrative_cap=2)
        with pytest.raises(ValueError, match="at most 1 allowed"):
            validate_prompt_plan(plan, 0.0, 15.0, 0, narrative_cap=1)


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
            prompt_hints: str = ""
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


class TestArcContinuity:
    """Sequential episode generation tells each call where the story stands."""

    def _episodes(self) -> list[dict[str, object]]:
        return [{"id": e, "start": 0.0, "end": 19.5, "file": f"{e}.mp3"} for e in ("e01", "e02")]

    def test_format_arc_positions(self):
        from app.prompts import format_arc

        assert format_arc("e02", self._episodes()) == {"index": 2, "total": 2, "id": "e02"}
        # unknown id degrades to the season middle, never crashes
        pos = format_arc("e99", self._episodes())
        assert pos["total"] == 2 and pos["index"] == 1

    def test_format_prior_arc_window_keeps_opening(self):
        from app.prompts import format_prior_arc

        prior = [
            {"id": "e01", "summary": "opening", "beats": ["b1"]},
            *[{"id": f"e{i:02d}", "summary": f"s{i}", "beats": []} for i in range(2, 10)],
        ]
        lines = format_prior_arc(prior, max_entries=4)
        assert len(lines) == 5  # opening + the last 4
        assert lines[0].startswith("e01 ")
        assert lines[-1].startswith("e09 ")

    def test_user_prompt_includes_prior_state_and_position(self):
        from app.prompts import _build_user_prompt, format_arc

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        episodes = self._episodes()
        position = format_arc("e02", episodes)
        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            episodes[1],
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
            position=position,
            prior_lines=["e01 (end state): the world is intact"],
        )
        assert "This is episode 2 of 2" in prompt
        assert "e01 (end state): the world is intact" in prompt
        assert "Continue from that state" in prompt

    def test_user_prompt_without_position_has_no_arc_block(self):
        from app.prompts import _build_user_prompt

        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = ""
            song: str = "test-song"

        prompt = _build_user_prompt(
            Cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        assert "This is episode" not in prompt


class TestSeasonInstructions:
    """system/prompt instructions from the season config reach the LLM calls."""

    def _cfg(self, **fields: str):  # type: ignore[no-untyped-def]
        @dataclass
        class Cfg:
            account: str = "testacc"
            season: str = "s01"
            provider: str = "pixverse"
            provider_model: str = "v7"
            prompt_hints: str = fields.get("prompt_hints", "")
            song: str = "test-song"
            system_instructions: str = fields.get("system_instructions", "")
            prompt_instructions: str = fields.get("prompt_instructions", "")

        return Cfg()

    def test_system_prompt_appends_instructions(self):
        from app.prompts import _system_prompt

        assert _system_prompt("base", self._cfg(system_instructions="be neon")) == "base\n\nbe neon"
        # no attribute at all: unchanged
        assert _system_prompt("base", object()) == "base"

    def test_user_prompt_appends_prompt_instructions(self):
        from app.prompts import _build_user_prompt

        prompt = _build_user_prompt(
            self._cfg(prompt_instructions="Always show rain."),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        assert "Always show rain." in prompt

    def test_user_prompt_without_instructions(self):
        from app.prompts import _build_user_prompt

        prompt = _build_user_prompt(
            self._cfg(),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        # no hints: the directive block is omitted entirely
        assert "binding" not in prompt
        assert "Prompt hints" not in prompt

    def test_user_prompt_frames_hints_as_binding(self):
        from app.prompts import HINTS_DIRECTIVE, _build_user_prompt

        prompt = _build_user_prompt(
            self._cfg(prompt_hints="neon noir"),
            {"genre": "pop"},
            {"id": "e01", "start": 0.0, "end": 19.5, "file": "e01-a.mp3"},
            {"name": "dancer"},
            None,
            [],
            {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
            {"summary": "x", "beats": ["b"]},
        )
        assert HINTS_DIRECTIVE in prompt
        assert "Prompt hints: neon noir" in prompt

    def test_episode_guideline_receives_prompt_hints(self, tmp_path):
        # the guideline call frames the hints as binding direction too:
        # beats must be hint-aware, not only via the season bible
        from app import prompts

        captured: list[str] = []
        cfg = self._cfg(prompt_hints="neon noir")

        def fake_chat_json(_llm, _system, user, validate, capture=None):  # pylint: disable=unused-argument
            captured.append(user)
            return validate({"summary": "s", "beats": ["b"]})

        original = prompts.llm_tools.chat_json
        prompts.llm_tools.chat_json = fake_chat_json
        try:
            out = prompts.generate_episode_summary(
                cfg,
                None,
                {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
                {"genre": "pop"},
                {"name": "dancer"},
                {"id": "e01", "start": 0.0, "end": 15.0},
                [],
                tmp_path,
                False,
            )
        finally:
            prompts.llm_tools.chat_json = original
        assert out["summary"] == "s"
        assert prompts.HINTS_DIRECTIVE in captured[0]
        assert "Prompt hints: neon noir" in captured[0]

    def test_episode_guideline_beats_are_clip_relative(self, tmp_path):
        # beats are written on the episode's own 0-based timeline, and the
        # aligned lyric cues are shifted onto the same clock
        from app import prompts

        captured: list[str] = []
        systems: list[str] = []

        def fake_chat_json(_llm, system, user, validate, capture=None):  # pylint: disable=unused-argument
            systems.append(system)
            captured.append(user)
            return validate({"summary": "s", "beats": ["b"]})

        original = prompts.llm_tools.chat_json
        prompts.llm_tools.chat_json = fake_chat_json
        try:
            prompts.generate_episode_summary(
                self._cfg(),
                None,
                {"synopsis": "s", "visual_direction": "v", "motifs": ["m"]},
                {"genre": "pop"},
                {"name": "dancer"},
                {"id": "e02", "start": 12.0, "end": 30.0},
                [(15.5, 16.0, "burn it down"), (20.0, 21.0, "run away")],
                tmp_path,
                False,
            )
        finally:
            prompts.llm_tools.chat_json = original
        user = captured[0]
        # the clip duration (0..18s) is stated for the beat timings
        assert "timeline runs 0 to 18.00 seconds" in user
        # lyric cues shifted by the episode start: 15.5 -> 3.5, 20.0 -> 8.0
        assert "(3.5s) burn it down" in user
        assert "(8.0s) run away" in user
        assert "(15.5s) burn it down" not in user
        # system prompt forbids the handoff-preamble openers
        assert "handoff preamble" in systems[0]


class TestPromptStale:
    """Reuse skips must verify the existing file describes the current episode.

    A song swap moves every cut while the old prompt files stay behind; the
    run must regenerate them instead of staying coherently stale.
    """

    def _entry(self, **overrides):
        entry = {"id": "e01", "file": "e01-x.mp3", "start": 0.0, "end": 15.0}
        entry.update(overrides)
        return entry

    def _write(self, tmp_path, entry):
        path = tmp_path / "s01-e01.txt"
        path.write_text(
            render_prompt(
                "acc",
                "s01",
                str(entry["id"]),
                str(entry["file"]),
                float(entry["start"]),
                float(entry["end"]),
                FakeCfg(),
                [_seq(0.0, 5.0), _seq(5.0, 10.0), _seq(10.0, 15.0)],
                [],
            ),
            encoding="utf-8",
        )
        return path

    def test_matching_file_not_stale(self, tmp_path):
        entry = self._entry()
        assert not prompt_is_stale(self._write(tmp_path, entry), entry)

    def test_moved_span_is_stale(self, tmp_path):
        entry = self._entry(start=1.0, end=16.0)
        assert prompt_is_stale(self._write(tmp_path, self._entry()), entry)

    def test_swapped_source_is_stale(self, tmp_path):
        entry = self._entry(file="new-song-e01.mp3")
        assert prompt_is_stale(self._write(tmp_path, self._entry()), entry)

    def test_corrupt_file_is_stale(self, tmp_path):
        path = tmp_path / "s01-e01.txt"
        path.write_text("no header separator anywhere", encoding="utf-8")
        assert prompt_is_stale(path, self._entry())


class TestCleanCueText:
    def test_trims_dangling_trailing_fragments(self):
        # the real test-season case: the ASR phrase ended on "that's"
        assert clean_cue_text("can you teach me Japanese I said hype hype that's") == "can you teach me Japanese I said hype hype"
        assert clean_cue_text("we were singin' along   and") == "we were singin' along"

    def test_strips_surrounding_punctuation_and_whitespace(self):
        assert clean_cue_text('  "my life" … ') == "my life"

    def test_never_eats_contentful_words(self):
        # mid-phrase words and meaningful endings stay untouched
        phrase = "your favorite singer wanna rap Baby lie La la Lisa"
        assert clean_cue_text(phrase) == phrase
        # at most CUE_MAX_TRIMS words are removed, so a deliberate fragment
        # chain cannot be consumed entirely
        assert clean_cue_text("and but so then of") == "and but so"

    def test_empty_result_when_nothing_renderable_remains(self):
        assert clean_cue_text("the") == ""
        assert clean_cue_text("   ") == ""


class TestDedupeCues:
    def test_same_time_duplicate_collapses(self):
        cues = [(1.24, 2.0, "I remember"), (1.24, 2.1, "I remember"), (2.64, 3.0, "forget it")]
        assert dedupe_cues(cues) == [cues[0], cues[2]]

    def test_repeated_hook_at_different_times_survives(self):
        cues = [(1.0, 1.5, "no stranger"), (18.28, 19.0, "no stranger")]
        assert dedupe_cues(cues) == cues

    def test_punctuation_differences_collapse(self):
        cues = [(5.0, 5.5, "hype hype, that's it!"), (5.0, 5.6, "HYPE HYPE that's it")]
        assert len(dedupe_cues(cues)) == 1


class TestValidatePromptOutput:
    def test_clean_plan_has_no_problems(self):
        seqs = [_seq(0, 5), _seq(5, 10), _seq(10, 14.2)]
        assert not validate_prompt_output(14.2, seqs, [])

    def test_start_offset_and_cut_gap_reported(self):
        seqs = [_seq(0.5, 5), _seq(5.4, 10)]
        problems = validate_prompt_output(10.0, seqs, [])
        assert any("starts at" in p for p in problems)
        assert any("gap" in p for p in problems)

    def test_tail_mismatch_reported(self):
        seqs = [_seq(0, 6), _seq(6, 9)]
        problems = validate_prompt_output(14.0, seqs, [])
        assert any("last cut" in p for p in problems)

    def test_small_tail_is_tolerated(self):
        seqs = [_seq(0, 14.14)]
        assert not validate_prompt_output(14.19, seqs, [])

    def test_out_of_clip_cue_decision_reported(self):
        cues = [(-1.2, 0.4, "early line"), (3.0, 3.5, "fine line")]
        problems = validate_prompt_output(10.0, [], cues, ["on-screen text", "skip"])
        assert len(problems) == 1
        assert "early line" in problems[0]
