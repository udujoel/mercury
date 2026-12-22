"""Newsletters rarely word one story the same way (ROADMAP task 74)."""

from datetime import UTC, datetime

from app.core.config import get_settings
from app.core.schemas import Item, SourceType
from app.pipeline import generate, newsletter_items
from app.pipeline.newsletter_items import (
    MergedStory,
    NewsletterItem,
    merge_by_subject,
    merge_same_event,
)


def _story(subject: str, outlet: str) -> NewsletterItem:
    return NewsletterItem(
        headline=subject,
        gist=f"{outlet} on {subject}",
        subject=subject,
        source_name=outlet,
    )


FED = [
    _story("Fed holds interest rates", "Morning Brew"),
    _story("Fed interest rates unchanged in December", "Axios"),
    _story("Interest rates: Fed stands pat", "The Information"),
]
CHIPS = _story("Senate chip export ruling", "Axios")


class _Judge:
    def __init__(self, answer):
        self.answer = answer
        self.pairs = []

    async def judge_claims(self, state, claims, *, timeout=20.0):
        self.pairs = state["pairs"]
        return {
            claim.key: self.answer(pair["a"]["headline"], pair["b"]["headline"])
            for claim, pair in zip(claims, state["pairs"], strict=True)
        }


async def test_one_story_in_three_wordings_becomes_one_with_three_outlets():
    judge = _Judge(lambda a, b: 0.95)
    out = await merge_same_event(merge_by_subject([*FED, CHIPS]), judge)
    assert [s.outlets for s in out] == [
        ["Morning Brew", "Axios", "The Information"],
        ["Axios"],
    ]
    assert not any("chip" in str(pair) for pair in judge.pairs)


async def test_a_pair_judged_different_is_not_joined_through_a_third():
    def answer(a, b):
        return 0.1 if {a, b} == {FED[0].headline, FED[2].headline} else 0.9

    out = await merge_same_event(merge_by_subject(FED), _Judge(answer))
    assert len(out) == 2


async def test_two_stories_in_one_newsletter_are_never_asked_about():
    judge = _Judge(lambda a, b: 0.95)
    stories = merge_by_subject(
        [
            _story("Fed holds interest rates", "Axios"),
            _story("Fed interest rates and housing", "Axios"),
        ]
    )
    assert await merge_same_event(stories, judge) == stories
    assert judge.pairs == []


async def test_no_judge_or_no_answer_changes_nothing():
    class _Broken:
        async def judge_claims(self, state, claims, *, timeout=20.0):
            raise TimeoutError

    stories = merge_by_subject(FED)
    for judge in (None, _Broken(), _Judge(lambda a, b: None)):
        assert await merge_same_event(stories, judge) == stories


async def test_the_judge_is_asked_about_no_more_than_its_limit(monkeypatch):
    monkeypatch.setattr(newsletter_items, "MAX_MERGE_PAIRS", 2)
    judge = _Judge(lambda a, b: 0.0)
    await merge_same_event(merge_by_subject(FED), judge)
    assert len(judge.pairs) == 2


async def test_the_briefing_uses_the_merge(monkeypatch):
    """The merge was tested and right, and in production it never merged."""

    async def _extract(llm, newsletters, provider):
        return FED

    monkeypatch.setattr(newsletter_items, "extract_items", _extract)
    monkeypatch.setattr(
        "app.providers.gemini_research.build_research_provider", lambda: None
    )
    issue = Item(
        source_type=SourceType.EMAIL,
        source_name="Axios",
        title="Today",
        timestamp=datetime(2026, 12, 22, tzinfo=UTC),
    )
    stories, _ = await generate._extract_newsletter_stories(
        None, [issue], _Judge(lambda a, b: 0.95)
    )
    assert [len(s.outlets) for s in stories] == [3]
    assert isinstance(stories[0], MergedStory)


async def test_a_third_newsletter_does_not_join_two_stories_of_another():
    """The pair inside one newsletter is never asked about, so it must not
    count as agreed."""
    stories = merge_by_subject(
        [
            _story("Fed holds interest rates", "Axios"),
            _story("Fed interest rates decision", "Morning Brew"),
            _story("Fed interest rates hit housing", "Axios"),
        ]
    )
    out = await merge_same_event(stories, _Judge(lambda a, b: 0.9))
    assert sorted(len(s.items) for s in out) == [1, 2]


async def test_the_merge_leaves_the_judge_time_for_the_gates():
    seen = []

    class _Clock(_Judge):
        async def judge_claims(self, state, claims, *, timeout=20.0):
            seen.append(timeout)
            return {}

    await merge_same_event(merge_by_subject(FED), _Clock(None))
    assert seen[0] <= get_settings().judgment_briefing_budget_seconds / 2


async def test_an_unanswered_pair_is_not_agreement():
    def answer(a, b):
        return None if {a, b} == {FED[0].headline, FED[2].headline} else 0.9

    out = await merge_same_event(merge_by_subject(FED), _Judge(answer))
    assert len(out) == 2
