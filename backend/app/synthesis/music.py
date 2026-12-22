"""
The intro, outro and interlude a briefing is topped and tailed with.

Three sets live in `assets/music/`, each an intro, an outro and a shorter
interlude. See that directory's README for what they sound like and where
they came from.

**Nothing here computes an offset.** That is deliberate and it is the whole
reason this module is thin: `stitch` adds music to the same `cursor_ms` it
advances for every turn, so a prepended intro moves every turn, chapter,
word timing and deep-link for free. A helper here that returned "how much
to shift by" would be a second place doing that arithmetic, which is
exactly the failure ADR-006 named.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from shutil import which

from pydub import AudioSegment

log = logging.getLogger(__name__)

# `backend/app/synthesis/music.py` -> repo root -> assets/music
MUSIC_ROOT = Path(__file__).resolve().parents[3] / "assets" / "music"

# The set used when settings say nothing. The crisp, news-forward one: Mercury
# is a news show, and this is the first thing it says about itself. Settings
# still offers the warmer two.
DEFAULT_SET = "broadsheet"

# A set named this means silence, and is not a missing set. Someone who
# wants no music should be able to say so rather than have it read as "use
# the default".
NO_MUSIC = "none"

# How loud a piece plays on its own, in the same average-level terms as the
# hosts (`stitch.VOICE_DBFS`), so the music sits just under them.
#
# A target rather than the flat gain this used to be. The nine tracks were
# generated at average levels nine decibels apart, so one gain left some sets
# clearly audible and others 16 dB under the hosts, which is background noise
# rather than a theme.
MUSIC_DBFS = -23.0
MUSIC_PEAK_DBFS = -3.0

# Where a piece stops being audible, relative to MUSIC_DBFS. Every track here
# fades out over its last seconds: the default intro is 8 seconds long and
# gone by 3.5, so measuring from the end of the FILE had the host talking over
# silence. Everything past this is cut before any timing is worked out.
AUDIBLE_BELOW_DB = 15.0
_WINDOW_MS = 100

# The bed: how far a piece drops when a host starts talking over it, and how
# long it lingers there. The voice comes in OVER the end of the piece, the way
# a radio host talks over the tail of a theme. The recording is already fading
# there, so the drop is small.
DUCK_MS = 1800
DUCK_GAIN_DB = -6.0

# The interlude's tail carries under the next voice for this long.
INTERLUDE_TAIL_MS = 400

# Between two stories inside a segment: the interlude's opening, quieter and
# faded. Short enough to read as a page turning and not as a chapter ending.
STING_MS = 900
STING_TAIL_MS = 300
STING_GAIN_DB = -4.0


@dataclass(frozen=True)
class MusicSet:
    """The three pieces, decoded. Any of them may be None.

    None is ordinary rather than an error: a set with no interlude is a
    briefing with no transitions, which is a fine thing to be. `stitch`
    checks each one, so a missing file costs that piece and nothing else —
    rule 7 at the level of a sound effect.
    """

    name: str
    intro: AudioSegment | None
    outro: AudioSegment | None
    interlude: AudioSegment | None

    @property
    def sting(self) -> AudioSegment | None:
        """The short piece between two stories, cut from the interlude so a
        set needs no fourth recording."""
        if self.interlude is None:
            return None
        # Levelled again: one set's interlude swells from nothing, and its
        # opening second is far quieter than the piece as a whole.
        cut = _at_level(self.interlude[:STING_MS]).apply_gain(STING_GAIN_DB)
        return cut.fade_out(len(cut) // 2)

    @property
    def is_silent(self) -> bool:
        return self.intro is None and self.outro is None and self.interlude is None


def load_music_set(name: str | None) -> MusicSet | None:
    """Load a set by name, or None when the briefing should have no music.

    Returns None for `"none"` and for an unknown name. Unknown rather than
    invalid: this value comes from a settings artifact written by a client
    that may be newer than this build, so a name we do not recognise is an
    ordinary event and must not fail the only run of the day. It is logged,
    because a briefing quietly losing its music is the kind of change nobody
    reports and everybody notices.
    """
    chosen = (name or DEFAULT_SET).strip().lower()
    if chosen == NO_MUSIC:
        return None

    # Checked ONCE, up front, rather than discovered three times inside
    # `_load`. Without it a machine with no ffmpeg logged the same failure
    # per track and said nothing about the cause being shared.
    #
    # Not a reason to bundle WAV instead. ffmpeg is already a hard
    # requirement of the production audio path — `_export` needs it for
    # mp4/aac and falls back to WAV without it — so a run that cannot
    # decode these mp3s is a run already shipping uncompressed audio. Both
    # workflows install it. Trading 1.7 MB of mp3 for roughly 10 MB of WAV
    # to remove a dependency the pipeline still has either way is the wrong
    # side of that bargain.
    if not which("ffmpeg"):
        log.error(
            "ffmpeg is not installed, so the music cannot be decoded and "
            "this briefing will ship WITHOUT it. The same missing binary "
            "also forces uncompressed WAV output — install ffmpeg.",
        )
        return None

    directory = MUSIC_ROOT / chosen
    if not directory.is_dir():
        log.error(
            "music set %r not found in %s; this briefing has no music. "
            "Known sets: %s",
            chosen,
            MUSIC_ROOT,
            ", ".join(available_sets()) or "none",
        )
        return None

    loaded = MusicSet(
        name=chosen,
        intro=_load(directory / "intro.mp3"),
        outro=_load(directory / "outro.mp3", ends_the_show=True),
        interlude=_load(directory / "interlude.mp3"),
    )
    if loaded.is_silent:
        log.error("music set %r has no readable tracks in %s", chosen, directory)
        return None
    return loaded


def available_sets() -> list[str]:
    """Set names on disk, for error messages and for tests that must not
    hardcode a list that can drift from the directory."""
    if not MUSIC_ROOT.is_dir():
        return []
    return sorted(p.name for p in MUSIC_ROOT.iterdir() if p.is_dir())


def _load(path: Path, *, ends_the_show: bool = False) -> AudioSegment | None:
    if not path.is_file():
        return None
    try:
        clip = AudioSegment.from_file(path)
    except FileNotFoundError:
        # ffprobe, not the track. pydub shells out to decode mp3, and what
        # it raises names a missing BINARY rather than a missing asset —
        # which sends whoever reads the log looking for the wrong thing.
        log.error(
            "could not decode music at %s because ffmpeg/ffprobe is not "
            "installed. The briefing will ship WITHOUT music. Install "
            "ffmpeg on this machine; the Actions workflows both do.",
            path,
        )
        return None
    except Exception:
        # A corrupt or truncated asset. Losing one sting is survivable;
        # failing the run over it is not.
        log.error("could not decode music at %s; skipping it", path, exc_info=True)
        return None
    return _at_level(_audible(clip, keep_end=ends_the_show))


def _audible(clip: AudioSegment, *, keep_end: bool = False) -> AudioSegment:
    """The clip without the near-silence at either end.

    `keep_end` for the outro: no voice follows it, so its recorded fade is
    the end of the show and cutting it would chop the last note.
    """
    floor = clip.dBFS - AUDIBLE_BELOW_DB
    loud = [
        at
        for at in range(0, len(clip), _WINDOW_MS)
        if clip[at : at + _WINDOW_MS].dBFS > floor
    ]
    if not loud:
        return clip
    if keep_end:
        return clip[loud[0] :]
    return clip[loud[0] : loud[-1] + _WINDOW_MS].fade_out(_WINDOW_MS)


def _at_level(clip: AudioSegment) -> AudioSegment:
    """Brought to `MUSIC_DBFS`, or as near as its peaks allow."""
    if clip.dBFS == float("-inf"):
        return clip
    gain = min(MUSIC_DBFS - clip.dBFS, MUSIC_PEAK_DBFS - clip.max_dBFS)
    return clip.apply_gain(gain)
