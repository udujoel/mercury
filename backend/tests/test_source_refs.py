"""
Grounding trail regression tests.

CLAUDE.md rule 3 says every factual claim must be grounded in the source
data, and PRD F-19 says every item mentioned in audio needs a tappable show-
notes entry. Both depend on `_build_source_refs` linking turns back to the
emails and events they discuss.

These tests exist because the end-to-end test cannot cover this: it drives
the pipeline with `FakeLLMProvider`, whose script is canned and therefore
talks about people and subjects that are not in the Gmail/Calendar fixtures.
The e2e run correctly produces zero SourceRefs and logs a warning about it.
That is honest behaviour for a fake that ignores its input, but it means the
matcher itself is only actually exercised here, against aligned data.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.core.schemas import CalendarEvent, Item, Segment, SourceType, Story, Turn
from app.pipeline.script_chain import _build_source_refs, _mentions


def _email(title: str, sender: str) -> Item:
    return Item(
        source_type=SourceType.EMAIL,
        source_name=sender,
        title=title,
        body="",
        timestamp=datetime(2026, 8, 21, 7, 0, tzinfo=UTC),
    )


def _event(title: str, event_id: str | None = None) -> CalendarEvent:
    return CalendarEvent(
        id=event_id or title,
        title=title,
        start=datetime(2026, 8, 21, 16, 0, tzinfo=UTC),
        end=datetime(2026, 8, 21, 17, 0, tzinfo=UTC),
    )


def _turn(text: str) -> Turn:
    return Turn(speaker="A", segment=Segment.INBOX, text=text)


# ── the matcher ───────────────────────────────────────────────


def test_matches_exact_title():
    assert _mentions("First up, the Q3 Budget Review at four.", "Q3 Budget Review")


def test_matches_paraphrased_title():
    """Hosts paraphrase. An exact-substring matcher fails here, which is why
    the matcher is token-based."""
    assert _mentions(
        "Maria sent over the Q3 budget review ahead of Friday.",
        "Q3 budget review before Friday",
        "Maria Chen",
    )


def test_matches_sender_first_name_only():
    """Hosts say 'Maria', not 'Maria Chen'."""
    assert _mentions(
        "Maria needs an answer before the review.", "Unrelated subject", "Maria Chen"
    )


def test_does_not_match_unrelated_turn():
    assert not _mentions(
        "The weather looks clear and warm all weekend.",
        "Q3 budget review before Friday",
        "Maria Chen",
    )


def test_does_not_match_on_a_single_common_token():
    """One incidental token overlap must not manufacture a false citation —
    a wrong source ref is worse than none, because it looks verified."""
    assert not _mentions(
        "Nothing else worth your time.",
        "Flash Sale: 30% off everything",
        "BrandCo Deals",
    )


# ── the builder ───────────────────────────────────────────────


def test_builds_refs_for_email_and_event():
    turns = [
        _turn("First up, the Q3 Budget Review at four this afternoon."),
        _turn("Maria sent the Q3 budget review over last night."),
        _turn("Otherwise the morning is clear."),
    ]
    emails = [_email("Q3 budget review before Friday", "Maria Chen")]
    events = [_event("Q3 Budget Review")]

    refs = _build_source_refs(turns, emails, events)

    assert refs, "aligned data must produce a grounding trail"
    assert {r.turn_index for r in refs} <= {0, 1}, "turn 2 mentions nothing"
    assert any(r.source_type is SourceType.CALENDAR for r in refs)
    assert any(r.source_type is SourceType.EMAIL for r in refs)


def test_turn_indices_point_at_the_right_turns():
    """The manifest seeks by turn_index, so an off-by-one here sends the
    show-notes tap to the wrong moment in the audio."""
    turns = [
        _turn("Good morning. Nothing to report yet."),
        _turn("Signals Weekly led with a piece on aggregation."),
    ]
    emails = [_email("This Week in Signals", "Signals Weekly")]

    refs = _build_source_refs(turns, emails, [])

    assert [r.turn_index for r in refs] == [1]


def test_empty_trail_is_warned_not_silent(caplog):
    """A blank sources list means nothing in the briefing can be checked.
    That is a rule 3 failure and must be visible in the logs."""
    turns = [_turn("Something entirely unrelated to any source.")]
    emails = [_email("Q3 budget review before Friday", "Maria Chen")]

    with caplog.at_level("WARNING"):
        refs = _build_source_refs(turns, emails, [])

    assert refs == []
    assert any("no SourceRefs matched" in r.message for r in caplog.records)


def test_no_warning_when_there_was_nothing_to_match():
    """An empty inbox and empty calendar legitimately produce no refs."""
    with_no_sources = _build_source_refs([_turn("Quiet morning.")], [], [])
    assert with_no_sources == []


# ── sender-name matching discipline ───────────────────────────


def test_a_stop_word_in_a_sender_name_does_not_match_everything():
    """'The Verge' splits into {"the", "verge"}, and the sender loop accepted
    any part longer than two characters — so "the" matched nearly every turn
    in the briefing. The Verge collected a SourceRef on cold_open, weather
    and sign_off: show notes filled with junk, and the grounding audit trail
    credited a publication for claims it had nothing to do with.
    """
    assert not _mentions(
        "Good morning Joel. It's Friday, and the day ahead looks quiet.",
        "Apple pushes back foldable iPhone to 2028",
        "The Verge",
    )


def test_a_distinctive_part_of_the_sender_name_still_matches():
    """The discipline must not cost the signal it was protecting. "Verge" on
    its own is still a strong, low-noise match, and hosts do say "Priya"
    rather than "Priya Raman"."""
    assert _mentions(
        "Verge is reporting the foldable slipped again.",
        "Apple pushes back foldable iPhone to 2028",
        "The Verge",
    )


def test_a_two_letter_sender_part_does_not_match():
    """Length discipline, same as `_distinctive_tokens`: an initial is not
    evidence of anything."""
    assert not _mentions(
        "So that's the shape of the morning.",
        "Quarterly numbers",
        "A B Consulting",
    )


def test_a_sender_made_entirely_of_stop_words_falls_through_to_the_title():
    """Nothing usable in the sender is not the same as a match. The matcher
    falls back to title tokens rather than matching on filler."""
    assert not _mentions(
        "And that's your weather for the day.",
        "Quarterly numbers from the finance team",
        "The Update",
    )


def test_full_sender_name_still_matches_verbatim():
    """The whole name is unambiguous however common its parts are, so the
    verbatim check ahead of the per-part loop is untouched."""
    assert _mentions(
        "The Verge has more on that.",
        "Unrelated subject",
        "The Verge",
    )


def test_a_junk_ref_does_not_reach_the_manifest():
    """The same bug at the level the user sees it: a publication credited on
    the weather and the sign-off."""
    turns = [
        Turn(
            speaker="A",
            segment=Segment.COLD_OPEN,
            text="Good morning Joel, and welcome to the briefing.",
        ),
        Turn(
            speaker="B",
            segment=Segment.WEATHER,
            text="Clear all day, with a high of twenty-four.",
        ),
        Turn(
            speaker="A",
            segment=Segment.SIGN_OFF,
            text="That's the morning. Have a good one.",
        ),
    ]
    emails = [_email("Apple pushes back foldable iPhone to 2028", "The Verge")]
    assert _build_source_refs(turns, emails, []) == []


def test_an_accented_sender_name_is_still_matched_on_its_own():
    """`[a-z0-9]+` did not just skip the accent, it split the word around it.

    "Élodie" tokenised to "lodie", and `\\blodie\\b` cannot match inside
    "élodie" because the é on its left is itself a word character — so the
    one host who names the sender produced no SourceRef and her email had no
    tappable show-notes entry (PRD F-19). Silent, and only for people whose
    names carry a diacritic.

    The title here is deliberately unmatchable, so this measures the sender
    loop rather than falling through to the title tokens.
    """
    assert _mentions(
        "Élodie says it is ready to go out.",
        "Quarterly numbers",
        "Élodie Durand",
    )


def test_an_accented_title_word_does_not_match_its_ascii_fragment():
    """The same regex invented tokens that were never in the text: "Réunion"
    became "union", so a turn about a trade union scored a full match against
    an email about a budget meeting and credited it in the show notes.
    """
    assert not _mentions(
        "The union agreed the budget, so that fight is over.",
        "Réunion budget",
        "Someone Else",
    )


# ── every ref carries the id of the thing it points at ────────


def test_every_ref_carries_the_id_of_the_item_it_points_at():
    """The client's only way to tell two refs apart.

    Without it the digest keys on (title, source_name), and every calendar
    ref has a `source_name` of "Calendar" — so two events sharing a title
    were indistinguishable and Home counted them as one.
    """
    turns = [_turn("Standup at ten, then the Q3 planning doc from Priya.")]
    emails = [_email("Q3 planning doc", "Priya Shah")]
    events = [_event("Standup", event_id="ev-standup")]

    refs = _build_source_refs(turns, emails, events)

    by_title = {r.title: r for r in refs}
    assert by_title["Standup"].item_id == "ev-standup"
    assert by_title["Q3 planning doc"].item_id == emails[0].id


def test_two_events_sharing_a_title_produce_two_distinguishable_refs():
    """`_mentions` matches a calendar event BY TITLE, so both of these match
    the same turn. Recurring meetings make this ordinary: two "1:1"s on one
    day is a normal calendar, not a pathological one."""
    turns = [_turn("You have two 1:1 slots today.")]
    events = [
        _event("1:1", event_id="ev-morning"),
        _event("1:1", event_id="ev-afternoon"),
    ]

    refs = [r for r in _build_source_refs(turns, [], events) if r.title == "1:1"]

    assert len(refs) == 2
    assert {r.item_id for r in refs} == {"ev-morning", "ev-afternoon"}


# ── stories told over several turns ───────────────────────────


def _news(title: str, cluster_id: str) -> Story:
    item = Item(
        source_type=SourceType.RSS,
        source_name="Outlet",
        title=title,
        timestamp=datetime(2026, 12, 22, tzinfo=UTC),
    )
    return Story(cluster_id=cluster_id, canonical=item, members=[item])


MARADONA = "Maradona medical team sentenced to prison over footballer's death"
RUBIALES = "Rubiales conviction upheld by Spanish Supreme Court"


def _told(*lines: tuple[str, bool]) -> list[Turn]:
    return [
        Turn(speaker="A", segment=Segment.WORLD, text=text, starts_story=starts)
        for text, starts in lines
    ]


def test_a_story_retold_over_several_turns_is_marked_once_where_it_starts():
    turns = _told(
        ("An Argentine court has handed down terms of up to ten years.", True),
        ("They looked after Diego Maradona, and the court blamed the team.", False),
        ("Prison, then, for a medical failure. His death was in 2020.", False),
        ("In Spain, the Supreme Court has upheld the Rubiales conviction.", True),
    )
    stories = [_news(RUBIALES, "r"), _news(MARADONA, "m")]
    refs = _build_source_refs(turns, [], [], stories)
    assert [(r.turn_index, r.cluster_id) for r in refs] == [(0, "m"), (3, "r")]


def test_a_stretch_that_matches_no_headline_is_left_unmarked():
    turns = _told(
        ("Elsewhere, a storm is moving up the coast.", True),
        ("The court will not sit this week because of it.", False),
    )
    assert _build_source_refs(turns, [], [], [_news(RUBIALES, "r")]) == []


RETOLD = (
    ("An Argentine court has handed down terms of up to ten years.", True),
    ("They looked after Diego Maradona, and Reuters says the team failed.", False),
    ("Prison, then, for a medical failure. His death was in 2020.", False),
)


def test_naming_an_outlet_does_not_stand_in_for_the_story():
    other = _news(RUBIALES, "r")
    other.members[0].source_name = "Reuters"
    refs = _build_source_refs(_told(*RETOLD), [], [], [other, _news(MARADONA, "m")])
    assert (0, "m") in [(r.turn_index, r.cluster_id) for r in refs]


def test_an_email_about_the_story_does_not_hide_that_it_was_told():
    email = _email("Trial verdict thoughts", "Priya")
    email.cluster_id = "m"
    turns = [_turn("Priya wrote about the trial verdict."), *_told(*RETOLD)]
    refs = _build_source_refs(turns, [email], [], [_news(MARADONA, "m")])
    assert (1, SourceType.RSS) in [(r.turn_index, r.source_type) for r in refs]


def test_common_words_scattered_over_a_stretch_are_not_a_story():
    turns = _told(
        ("In Argentina the court has spoken.", True),
        ("The ruling was long expected.", False),
        ("It now goes to the supreme body there.", False),
    )
    stories = [_news("Supreme Court tariff ruling", "s")]
    assert _build_source_refs(turns, [], [], stories) == []


def test_the_runner_up_to_a_story_already_told_is_not_marked():
    close = _news("Maradona prison team medical charity appeal opens", "charity")
    turns = _told((MARADONA, True), *RETOLD)
    refs = _build_source_refs(turns, [], [], [_news(MARADONA, "m"), close])
    assert {r.cluster_id for r in refs} == {"m"}


def test_an_outlet_named_in_the_opening_turn_is_not_listed_twice():
    story = _news(MARADONA, "m")
    story.members[0].source_name = "Reuters"
    turns = _told(
        ("Reuters reports terms of up to ten years in Argentina.", True),
        ("They looked after Diego Maradona, and the team failed.", False),
        ("Prison, then, for a medical failure. His death was in 2020.", False),
    )
    refs = _build_source_refs(turns, [], [], [story])
    assert [(r.turn_index, r.cluster_id) for r in refs] == [(0, "m")]
