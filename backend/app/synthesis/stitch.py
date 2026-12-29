"""
Audio synthesis and stitching.

Four things here are easy to skip and all four are the difference between
"two voices alternating" and "a news show":

1. Parallel synthesis. A 60-turn briefing serialised takes minutes.
2. Inter-turn pacing. Different-speaker gaps must be longer than
   same-speaker gaps. This is what your ear reads as turn-taking.
3. Loudness normalisation. Different voices synthesise at different levels
   and the jump between them is jarring.
4. Punctuation. A theme the hosts talk over, a piece of music between
   chapters, a sting between stories and a beat of silence elsewhere, so the
   listener can hear the running order without being told it.
"""

from __future__ import annotations

import asyncio
import io
import logging
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydub import AudioSegment
from pydub.utils import which

from app.core.providers import TTSProvider, WordTiming
from app.core.schemas import (
    SEGMENT_LABELS,
    BriefingManifest,
    Segment,
    SourceRef,
    Turn,
    WordSpan,
)
from app.synthesis.music import (
    DUCK_GAIN_DB,
    DUCK_MS,
    INTERLUDE_TAIL_MS,
    STING_TAIL_MS,
    load_music_set,
)

log = logging.getLogger(__name__)


class EmptyBriefingError(RuntimeError):
    """Every turn failed to synthesize, so there is no briefing to store.

    This is a hard failure rather than the graceful degradation CLAUDE.md rule
    7 asks for, and the distinction is the whole point. Rule 7 is about a
    briefing that ships missing a segment; this is a briefing with nothing
    audible in it at all, and shipping it is worse than shipping nothing:

      - it exits 0, so Actions goes green and no failure email is sent;
      - it stores a manifest, and generation is idempotent, so every later run
        that day declines to replace it;
      - the phone gets a valid manifest and 0ms of audio.

    Silent, self-perpetuating, and indistinguishable from success. A run that
    produced no audible turns must fail loudly and must not persist.
    """


# Pacing. Tuned by ear — these numbers matter more than they look.
GAP_DIFFERENT_SPEAKER_MS = 220
GAP_SAME_SPEAKER_MS = 80
# A quick reply lands quickly. The same gap before "Really?" and before a
# paragraph is what makes two voices sound like they are reading in turn.
GAP_QUICK_REPLY_MS = 130
QUICK_REPLY_WORDS = 6
# The breath before a new story or a new segment that gets no music.
GAP_NEW_SUBJECT_MS = 600

# The segments that open with the full interlude. The others are a few lines
# each, and three seconds of music around a two-line forecast makes the first
# minute mostly music.
CHAPTERS = frozenset({Segment.CALENDAR, Segment.INBOX, Segment.WORLD})

# The level each clip is mixed at, and the finished loudness.
#
# Two numbers because one was clipping. Speech peaks 16 to 20 dB above its own
# average, so gaining every clip straight to -16 pushed peaks past full scale
# and flattened them. Mix with headroom, then let the master bring the whole
# show up through a compressor and a limiter, to about -16 LUFS, which is where
# Apple asks podcasts to sit.
VOICE_DBFS = -20.0
PEAK_DBFS = -1.0
MASTER_FILTER = (
    "highpass=f=60,"
    "acompressor=threshold=-22dB:ratio=2.2:attack=12:release=180:makeup=2,"
    "alimiter=limit=0.84:attack=5:release=60:level=false"
)

# The hosts sit slightly apart, as they would across a table. Slight, because
# people listen with one earbud in.
PAN = {"A": -0.14, "B": 0.14}
MAX_CONCURRENT_TTS = 8

# pydub's mp4/aac export shells out to ffmpeg. Machines without it (this one,
# for example) can only export formats pydub/audioop handle natively — WAV
# chief among them. Detect availability once per call rather than assuming.
COMPRESSED_FORMAT = "mp4"
COMPRESSED_EXTENSION = "m4a"
FALLBACK_FORMAT = "wav"


def ffmpeg_available() -> bool:
    return which("ffmpeg") is not None


async def synthesize_briefing(
    turns: list[Turn],
    *,
    tts: TTSProvider,
    briefing_id: str,
    audio_url_for: Callable[[str], str],
    sources: list[SourceRef],
    degraded_sources: list[str] | None = None,
    degraded_attempts: int = 0,
    music_set: str | None = None,
) -> tuple[bytes, BriefingManifest, str]:
    """Synthesise every turn, stitch, and emit the timing manifest.

    `audio_url_for` is called with the audio format actually produced
    ("m4a" if ffmpeg is available, "wav" if it fell back) and must return
    the URL/path the manifest should point at — callers decide that once
    they know the real extension, since it's typically the storage layer
    that names the file.

    Returns (audio_bytes, manifest, audio_format).
    """

    # Decide the provider BEFORE the first turn, when it can be decided.
    #
    # `FallbackTTSProvider` used to discover an unusable primary on turn one
    # and switch mid-run, so the briefing changed narrator partway and only
    # its first turns carried word timings. Two words up front settle it, and
    # the listener gets two voices instead of three.
    #
    # `getattr` rather than an isinstance check or a protocol method: the
    # plain providers have nothing to probe, and requiring every TTSProvider
    # to grow a no-op would be the protocol serving one caller.
    probe = getattr(tts, "probe", None)
    if probe is not None:
        await probe()

    clips = await _synthesize_all(turns, tts)

    # None means NO music here, not "the default set".
    #
    # The stitcher adds only what it is told to add. Defaulting at this
    # level would give every caller music — including the tests that assert
    # turn timings, which would then be asserting against an eight-second
    # offset nobody asked for. The PRODUCT default lives one level up, in
    # `generate_briefing`, where it is a decision about briefings rather
    # than about audio assembly.
    music = load_music_set(music_set) if music_set else None

    combined = AudioSegment.silent(duration=0)
    cursor_ms = 0
    # Music still playing when a voice comes in over it: (position, clip).
    # Laid in after the loop with `overlay`, which changes no length, so the
    # cursor stays the only thing that decides an offset (ADR-006).
    beds: list[tuple[int, AudioSegment]] = []

    def play(piece: AudioSegment, tail_ms: int) -> None:
        """Play `piece`, letting its last `tail_ms` run on under the voice."""
        nonlocal combined, cursor_ms
        tail_ms = min(tail_ms, len(piece))
        clear = len(piece) - tail_ms
        combined += piece[:clear]
        cursor_ms += clear
        beds.append((cursor_ms, _duck(piece[clear:])))

    # The intro goes in FIRST, on the same cursor the loop advances, so every
    # turn, chapter, word timing and story deep-link moves with it for free.
    # Adding it afterwards and correcting the numbers would be a second place
    # doing the arithmetic, which is how words light up ahead of the voice.
    if music and music.intro is not None:
        play(music.intro, DUCK_MS)

    # Only turns that actually made it into the audio belong in the manifest.
    # A skipped turn keeps start_ms/end_ms as None, and the manifest's whole
    # job is driving transcript sync — shipping a turn with no timing means
    # the client either crashes decoding it (the iOS model types start_ms as
    # a non-optional Int) or renders a sentence that is never spoken, which
    # desyncs everything after it. Rule 7 says degrade gracefully, and the
    # graceful degradation is a briefing missing one line, not a manifest
    # that lies about its own audio.
    rendered: list[Turn] = []
    # Old index -> new index, for remapping SourceRefs after compaction.
    index_map: dict[int, int] = {}

    for idx, (turn, synthesized) in enumerate(zip(turns, clips, strict=True)):
        if synthesized is None:
            log.error(
                "turn %d failed to synthesize; dropping it from the manifest "
                "so transcript sync stays aligned: %.60s",
                idx,
                turn.text,
            )
            continue

        clip, word_timings = synthesized
        # Loudness normalisation is gain only; it does not change duration,
        # so the timings stay valid across it.
        clip = _normalize_loudness(clip).set_channels(2).pan(PAN[turn.speaker])

        if rendered:
            prev = rendered[-1]
            new_segment = turn.segment is not prev.segment
            if music and new_segment and turn.segment in CHAPTERS:
                piece, tail_ms = music.interlude, INTERLUDE_TAIL_MS
            elif music and turn.starts_story and not new_segment:
                piece, tail_ms = music.sting, STING_TAIL_MS
            else:
                piece, tail_ms = None, 0
            gap = _gap_before(turn, prev)
            combined += AudioSegment.silent(duration=gap)
            cursor_ms += gap
            if piece is not None:
                play(piece, tail_ms)

        turn.start_ms = cursor_ms
        turn.end_ms = cursor_ms + len(clip)
        # Relative to the clip -> absolute in the stitched file, computed
        # HERE and only here. When intro music is prepended (ROADMAP task 3)
        # it moves `cursor_ms`, and every word moves with it for free — the
        # failure ADR-006 named is a second place doing this arithmetic.
        turn.words = [
            WordSpan(
                word=w.word,
                start_ms=cursor_ms + w.start_ms,
                end_ms=cursor_ms + w.end_ms,
            )
            for w in word_timings
        ] or None
        index_map[idx] = len(rendered)
        rendered.append(turn)
        combined += clip
        cursor_ms = turn.end_ms

    if not rendered:
        # Before _export, deliberately: there is nothing worth encoding, and
        # raising here means `generate_briefing` never reaches storage.save(),
        # so no empty manifest is written to block tomorrow's replacement.
        raise EmptyBriefingError(
            f"every one of the {len(turns)} turns in briefing {briefing_id} "
            "failed to synthesize or decode, so there is no audio to store. "
            "Check the per-turn errors for TTS provider or local media "
            "decoder failures. Refusing to store an empty briefing: it would "
            "exit 0, look like success, and then block its own replacement "
            "for the rest of the day."
        )

    for position, bed in beds:
        combined = combined.overlay(bed, position=position)

    # The outro's opening comes in under the sign-off and the rest follows it.
    # It carries no timings, so nothing has to move for it.
    if music and music.outro is not None:
        under = min(DUCK_MS, len(music.outro), len(combined))
        rising = music.outro[:under].apply_gain(DUCK_GAIN_DB).fade_in(under)
        combined = combined.overlay(rising, position=len(combined) - under)
        combined += music.outro[under:]

    audio_bytes, audio_format = _export(combined)

    manifest = BriefingManifest(
        briefing_id=briefing_id,
        generated_at=datetime.now(UTC),
        # The duration of the FILE, not of the segment it was built from.
        #
        # AAC encoding pads to a frame boundary, so the exported audio can
        # be a few milliseconds longer than `len(combined)`. That gap was
        # invisible until music arrived and the e2e test — which asserts the
        # manifest against the real decoded audio — caught 20ms of it.
        #
        # Small, but the manifest's whole job is describing the file the
        # phone downloads. A duration that is not that file's duration is
        # the same class of untruth as a turn timing that does not match
        # its audio, and this project has shipped one of those already.
        duration_ms=_exported_duration_ms(audio_bytes, audio_format, combined),
        audio_url=audio_url_for(audio_format),
        segments=_segment_offsets(rendered),
        turns=rendered,
        sources=_remap_source_refs(sources, index_map),
        degraded_sources=list(degraded_sources or []),
        degraded_attempts=degraded_attempts,
        # Read AFTER every turn is synthesised, so a provider that switched
        # mid-run counts as well as one the probe switched up front. Only a
        # provider that can fall back carries the attribute; a run configured
        # for Google has nothing to report.
        narrator_fallback=bool(getattr(tts, "failed_over", False)),
    )

    log.info(
        "synthesized %s: %d turns, %.1fs, %.1fKB, format=%s",
        briefing_id,
        len(turns),
        len(combined) / 1000,
        len(audio_bytes) / 1024,
        audio_format,
    )

    return audio_bytes, manifest, audio_format


def _remap_source_refs(
    sources: list[SourceRef], index_map: dict[int, int]
) -> list[SourceRef]:
    """Rebase SourceRef.turn_index onto the compacted turn list.

    `_build_source_refs` numbers refs against the ORIGINAL script, but turns
    whose TTS failed are dropped from the manifest. Passing the refs through
    unchanged meant a ref for a dropped turn attached to whatever unrelated
    turn now occupies that index, and every later ref was off by one or
    pointed past the end — so tapping a show-notes entry would seek to the
    wrong moment, or the wrong source would be credited for a claim. That is
    a grounding failure (rule 3), not a cosmetic one: the audit trail would
    confidently cite the wrong thing.
    """
    remapped: list[SourceRef] = []
    for ref in sources:
        new_index = index_map.get(ref.turn_index)
        if new_index is None:
            log.debug(
                "dropping source ref for un-synthesised turn %d (%s)",
                ref.turn_index,
                ref.title[:60],
            )
            continue
        remapped.append(ref.model_copy(update={"turn_index": new_index}))
    return remapped


def _exported_duration_ms(
    data: bytes, audio_format: str, fallback: AudioSegment
) -> int:
    """How long the exported bytes actually are.

    Falls back to the pre-export segment when the result cannot be decoded
    — on a machine with no ffmpeg an m4a is unreadable, and a manifest that
    is a few milliseconds out beats a run that dies measuring itself.
    """
    try:
        return len(AudioSegment.from_file(io.BytesIO(data), format=_sniff_format(data)))
    except Exception:
        log.warning(
            "could not measure the exported %s; using the pre-export length, "
            "which may differ by a frame",
            audio_format,
        )
        return len(fallback)


def _duck(tail: AudioSegment) -> AudioSegment:
    """The end of a piece, dropped under a voice and faded away."""
    if not len(tail):
        return tail
    return tail.apply_gain(DUCK_GAIN_DB).fade_out(len(tail) // 2)


def _gap_before(turn: Turn, prev: Turn) -> int:
    """The silence between two turns, from what a listener would expect."""
    if turn.segment is not prev.segment or turn.starts_story:
        return GAP_NEW_SUBJECT_MS
    if turn.speaker == prev.speaker:
        return GAP_SAME_SPEAKER_MS
    if len(turn.text.split()) <= QUICK_REPLY_WORDS:
        return GAP_QUICK_REPLY_MS
    return GAP_DIFFERENT_SPEAKER_MS


def _export(combined: AudioSegment) -> tuple[bytes, str]:
    """Export the stitched audio, preferring compressed m4a/aac but falling
    back to WAV — loudly — when ffmpeg isn't available or the export fails.
    Never crashes the run over an audio format; a briefing with WAV audio
    beats no briefing at all."""

    if ffmpeg_available():
        try:
            # Export to a real .m4a file rather than a BytesIO buffer. pydub
            # hands a buffer to ffmpeg as an extensionless temp file, and the
            # mp4 muxer needs a seekable, identifiable target — it fails there
            # with a bare "error code: -5" and no message. The "ipod" muxer is
            # ffmpeg's m4a writer and is the reliable path for AAC-in-MP4.
            with tempfile.NamedTemporaryFile(suffix=".m4a", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                combined.export(
                    str(tmp_path),
                    format="ipod",
                    codec="aac",
                    # Stereo now that there is something in it: about 5 MB for
                    # seven minutes.
                    bitrate="96k",
                    parameters=["-af", MASTER_FILTER],
                )
                data = tmp_path.read_bytes()
            finally:
                tmp_path.unlink(missing_ok=True)
            if not data:
                raise RuntimeError("ffmpeg produced an empty m4a file")
            return data, COMPRESSED_EXTENSION
        except Exception:
            log.exception(
                "ffmpeg is installed but m4a/aac export failed; falling " "back to WAV"
            )
    else:
        log.warning(
            "ffmpeg not found on this machine — pydub cannot export "
            "compressed audio (mp4/aac) without it. Falling back to WAV. "
            "Install ffmpeg to produce smaller, streamable audio in "
            "production."
        )

    buf = io.BytesIO()
    combined.export(buf, format=FALLBACK_FORMAT)
    return buf.getvalue(), FALLBACK_FORMAT


async def _synthesize_all(
    turns: list[Turn], tts: TTSProvider
) -> list[tuple[AudioSegment, tuple[WordTiming, ...]] | None]:
    """The clip for each turn and its word timings, or None where TTS failed.

    The timings come back RELATIVE to their own clip, because the provider
    has no idea where the turn will land. They are made absolute in
    `synthesize_and_stitch`, at the one point that knows.
    """
    sem = asyncio.Semaphore(MAX_CONCURRENT_TTS)

    async def one(turn: Turn) -> tuple[AudioSegment, tuple[WordTiming, ...]] | None:
        async with sem:
            voice = tts.voice_a if turn.speaker == "A" else tts.voice_b
            try:
                speech = await tts.synthesize(turn.text, voice)
                raw = speech.audio
                return (
                    AudioSegment.from_file(io.BytesIO(raw), format=_sniff_format(raw)),
                    speech.words,
                )
            except Exception as exc:
                # Log the cause inline, not just a traceback: these failures
                # are intermittent (2 of 43 turns on a live run, both
                # speakers, ordinary text lengths), so the message is the
                # only way to tell a rate limit from a bad payload.
                log.error(
                    "TTS failed for turn (%s, %d chars) [%s: %s]: %.60s",
                    turn.speaker,
                    len(turn.text),
                    type(exc).__name__,
                    exc,
                    turn.text,
                )
                return None

    return await asyncio.gather(*(one(t) for t in turns))


def _sniff_format(raw: bytes) -> str | None:
    """Best-effort container sniffing so WAV clips (FakeTTSProvider's
    output, produced with the stdlib `wave` module) can be decoded by
    pydub's native WAV path — which needs neither ffmpeg nor ffprobe —
    instead of falling through to the ffmpeg-backed generic path. Returns
    None (auto-detect via ffmpeg/ffprobe) for anything that isn't WAV,
    which is what live providers' MP3 output already requires."""
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "wav"
    return None


def _normalize_loudness(clip: AudioSegment) -> AudioSegment:
    """Every turn at the same average level, with its peaks intact."""
    if clip.dBFS == float("-inf"):
        return clip
    return clip.apply_gain(min(VOICE_DBFS - clip.dBFS, PEAK_DBFS - clip.max_dBFS))


def _segment_offsets(turns: list[Turn]) -> list[dict]:
    """First turn of each segment becomes the chapter seek point."""
    out: list[dict] = []
    seen: set[str] = set()
    for turn in turns:
        key = turn.segment.value
        if key in seen or turn.start_ms is None:
            continue
        seen.add(key)
        out.append(
            {
                "id": key,
                "label": SEGMENT_LABELS[turn.segment],
                "start_ms": turn.start_ms,
            }
        )
    return out
