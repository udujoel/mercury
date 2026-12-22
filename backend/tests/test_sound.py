"""The news-show sound: levels, stings, talk-over and the Google voices.

What matters most is that none of it can put a timing out. Every offset in
the manifest is measured against the finished file (ADR-006), so each test
here either checks the arithmetic or checks the audio it describes.
"""

from __future__ import annotations

import io

import pytest
from pydub import AudioSegment
from pydub.generators import Sine

from app.core.config import get_settings
from app.core.schemas import Segment, Turn
from app.providers.fake_tts import FakeTTSProvider
from app.synthesis import stitch
from app.synthesis.music import (
    DUCK_MS,
    INTERLUDE_TAIL_MS,
    MUSIC_DBFS,
    MUSIC_PEAK_DBFS,
    STING_TAIL_MS,
    MusicSet,
    available_sets,
    load_music_set,
)
from app.synthesis.stitch import (
    GAP_DIFFERENT_SPEAKER_MS,
    GAP_NEW_SUBJECT_MS,
    GAP_QUICK_REPLY_MS,
    synthesize_briefing,
)

LONG = "The bridge closes on Monday and stays closed until spring."


def _turn(speaker, segment, text=LONG, **kw) -> Turn:
    return Turn(speaker=speaker, segment=segment, text=text, **kw)


async def _stitch(turns, music: MusicSet | None = None, monkeypatch=None):
    if music is not None:
        monkeypatch.setattr(stitch, "load_music_set", lambda _: music)
    return await synthesize_briefing(
        turns,
        tts=FakeTTSProvider(),
        briefing_id="x",
        audio_url_for=lambda fmt: f"x.{fmt}",
        sources=[],
        music_set="test" if music is not None else None,
    )


@pytest.fixture
def _wav(monkeypatch):
    """Uncompressed, so the samples can be read back exactly."""
    monkeypatch.setattr(stitch, "ffmpeg_available", lambda: False)


def _tones() -> MusicSet:
    return MusicSet(
        name="test",
        intro=Sine(990).to_audio_segment(duration=4000),
        outro=Sine(990).to_audio_segment(duration=4000),
        interlude=Sine(990).to_audio_segment(duration=3000),
    )


def _gap(manifest, i: int) -> int:
    return manifest.turns[i].start_ms - manifest.turns[i - 1].end_ms


async def test_pacing_follows_the_conversation(_wav):
    _, manifest, _ = await _stitch(
        [
            _turn("A", Segment.WORLD),
            _turn("B", Segment.WORLD, "Since when?"),
            _turn("A", Segment.WORLD),
            _turn("B", Segment.WORLD, starts_story=True),
        ]
    )
    assert _gap(manifest, 1) == GAP_QUICK_REPLY_MS
    assert _gap(manifest, 2) == GAP_DIFFERENT_SPEAKER_MS
    assert _gap(manifest, 3) == GAP_NEW_SUBJECT_MS


async def test_a_sting_plays_between_stories_and_moves_what_follows(_wav, monkeypatch):
    music = _tones()
    _, manifest, _ = await _stitch(
        [_turn("A", Segment.WORLD), _turn("B", Segment.WORLD, starts_story=True)],
        music,
        monkeypatch,
    )
    assert _gap(manifest, 1) == GAP_NEW_SUBJECT_MS + len(music.sting) - STING_TAIL_MS


async def test_a_story_that_opens_a_segment_gets_the_interlude_alone(_wav, monkeypatch):
    music = _tones()
    _, manifest, _ = await _stitch(
        [_turn("A", Segment.INBOX), _turn("B", Segment.WORLD, starts_story=True)],
        music,
        monkeypatch,
    )
    expected = GAP_NEW_SUBJECT_MS + len(music.interlude) - INTERLUDE_TAIL_MS
    assert _gap(manifest, 1) == expected


async def test_small_segments_get_a_breath_and_no_music(_wav, monkeypatch):
    _, manifest, _ = await _stitch(
        [_turn("A", Segment.COLD_OPEN), _turn("B", Segment.WEATHER)],
        _tones(),
        monkeypatch,
    )
    assert _gap(manifest, 1) == GAP_NEW_SUBJECT_MS


async def test_the_host_talks_over_the_end_of_the_theme(_wav, monkeypatch):
    """Both halves: the voice starts early AND the music is still under it.
    A bed that never plays would satisfy the timing on its own."""
    music = _tones()
    turns = lambda: [_turn("A", Segment.COLD_OPEN, " ".join([LONG] * 3))]  # noqa: E731
    audio, manifest, _ = await _stitch(turns(), music, monkeypatch)
    start = manifest.turns[0].start_ms
    assert start == len(music.intro) - DUCK_MS

    dry_audio, dry, _ = await _stitch(turns())
    mixed = AudioSegment.from_wav(io.BytesIO(audio))
    voice = AudioSegment.from_wav(io.BytesIO(dry_audio))
    assert len(mixed) == start + len(voice) + len(music.outro) - DUCK_MS
    # By level, not by sample: the mix runs at the music's sample rate.
    under = mixed[start + 100 : start + 600].dBFS - voice[100:600].dBFS
    after = mixed[start + 3000 : start + 4000].dBFS - voice[3000:4000].dBFS
    assert under > 1
    assert abs(after) < 0.3


async def test_a_briefing_shorter_than_the_talk_over_still_ships(_wav, monkeypatch):
    """A mixing nicety must never cost the morning (rule 7)."""
    _, manifest, _ = await _stitch(
        [_turn("A", Segment.COLD_OPEN, "Hi.")], _tones(), monkeypatch
    )
    assert manifest.turns[0].end_ms <= manifest.duration_ms


def test_no_clip_is_pushed_past_full_scale():
    """Speech peaks far above its average. Gaining to an average alone
    flattened the peaks of every briefing before this."""
    quiet = Sine(220).to_audio_segment(duration=4000, volume=-40)
    spike = Sine(220).to_audio_segment(duration=20, volume=-2)
    out = stitch._normalize_loudness(quiet + spike)
    assert out.max_dBFS <= stitch.PEAK_DBFS + 0.1


@pytest.mark.parametrize("name", ["paper", "broadsheet", "first-light"])
def test_every_piece_of_music_is_brought_to_the_same_level(name):
    assert name in available_sets()
    music = load_music_set(name)
    for piece in (music.intro, music.outro, music.interlude):
        assert piece.max_dBFS <= MUSIC_PEAK_DBFS + 0.1
        at_level = abs(piece.dBFS - MUSIC_DBFS) < 0.5
        assert at_level or abs(piece.max_dBFS - MUSIC_PEAK_DBFS) < 0.5


@pytest.mark.parametrize("name", ["paper", "broadsheet", "first-light"])
def test_the_real_recordings_are_still_audible_under_the_voice(name):
    """Steady tones hid this: every bundled track fades to nothing seconds
    before its file ends, so the talk-over was over silence."""
    music = load_music_set(name)
    bed = stitch._duck(music.intro[-DUCK_MS:])
    assert bed[:600].dBFS > stitch.VOICE_DBFS - 22
    # The show ends on the recording's own fade, not on a cut.
    assert music.outro[-100:].dBFS < MUSIC_DBFS - 30
    assert music.sting.dBFS > MUSIC_DBFS - 10
    assert music.sting[:300].dBFS > MUSIC_DBFS - 12


# ── Google voices ─────────────────────────────────────────────────────


class InvalidArgument(Exception):
    """Named as the Google client names it; the provider matches on that."""


def _google(refuse):
    """The provider without its client: `refuse(text, voice)` decides."""
    from app.providers.google_tts import GoogleTTSProvider

    settings = get_settings()
    provider = GoogleTTSProvider.__new__(GoogleTTSProvider)
    provider._voice_a = settings.tts_voice_host_a
    provider._voice_b = settings.tts_voice_host_b
    used: list[str] = []

    def synthesize(text, voice):
        used.append(voice)
        if refuse(text, voice):
            raise InvalidArgument("no")
        return b"audio"

    provider._sync_synthesize = synthesize
    return provider, used


async def test_a_refused_voice_falls_back_to_the_same_hosts_neural2():
    provider, used = _google(lambda _, voice: "Chirp" in voice)
    await provider.synthesize("x", provider.voice_a)
    await provider.synthesize("x", provider.voice_b)
    assert used[1::2] == ["en-US-Neural2-F", "en-US-Neural2-D"]


async def test_one_refused_sentence_does_not_move_the_rest():
    provider, used = _google(lambda text, voice: text == "bad" and "Chirp" in voice)
    await provider.synthesize("bad", provider.voice_a)
    await provider.synthesize("good", provider.voice_a)
    assert used[-1] == provider.voice_a


async def test_the_stand_in_is_not_itself_replaced():
    provider, used = _google(lambda *_: True)
    with pytest.raises(InvalidArgument):
        await provider.synthesize("x", provider.voice_a)
    assert len(used) == 2


async def test_a_refusal_after_retries_still_reaches_the_stand_in(monkeypatch):
    async def instantly(_):
        return None

    monkeypatch.setattr("app.providers.google_tts.asyncio.sleep", instantly)
    provider, used = _google(lambda *_: False)
    answers = [RuntimeError("busy")] * 4 + [InvalidArgument("no"), None]

    def synthesize(text, voice):
        used.append(voice)
        if (error := answers.pop(0)) is not None:
            raise error
        return b"audio"

    provider._sync_synthesize = synthesize
    await provider.synthesize("x", provider.voice_a)
    assert used[-1] == "en-US-Neural2-F"


def test_a_british_host_stays_british():
    provider, _ = _google(lambda *_: False)
    provider._voice_b = "en-GB-Chirp3-HD-Achird"
    assert provider._stand_in_for(provider._voice_b) == "en-GB-Neural2-B"
