"""Stories go past the headline, and a thin script is noticed.

Every briefing from 2 December 2026 ran at under half its length, because
the hosts were given 700 characters of one article, nothing measured the
draft, and every revision was thrown away for being as short as the draft
it replaced (ROADMAP tasks 64 and 65).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.providers import Findings, ResearchSource
from app.core.schemas import (
    BriefingLength,
    Item,
    Segment,
    SourceType,
    Story,
    Turn,
)
from app.pipeline import script_chain
from app.pipeline.digest import research_background
from app.pipeline.generate import _warn_if_short
from app.pipeline.script_chain import (
    _deepen_thin_segments,
    _excerpt,
    _format_stories,
    _is_usable_revision,
    word_plan,
)

NOW = datetime(2026, 12, 22, 6, 0, tzinfo=UTC)


def _item(source: str, title: str, body: str, kind=SourceType.RSS) -> Item:
    return Item(
        source_type=kind,
        source_name=source,
        title=title,
        body=body,
        url=f"https://example.test/{source}",
        timestamp=NOW,
        cluster_id="c1",
    )


def _story(*members: Item, cluster_id="c1") -> Story:
    return Story(cluster_id=cluster_id, canonical=members[0], members=list(members))


def _turns(segment: Segment, words: int, speakers="AB") -> list[Turn]:
    each = words // len(speakers)
    return [
        Turn(speaker=s, segment=segment, text=" ".join(["word"] * each))
        for s in speakers
    ]


# ── What the hosts are given ──────────────────────────────────────────


async def test_the_hosts_see_every_outlets_version_and_the_background():
    story = _story(
        _item("Reuters", "Bridge to close", "Lead body."),
        _item("BBC", "Bridge shut", "The unions object."),
        _item("Reuters", "Bridge follow-up", "Same outlet again."),
        _item("Morning Brew", "Your Tuesday", "Whole issue.", SourceType.EMAIL),
    )

    class Provider:
        async def research(self, subject, *, timeout=30.0):
            raise AssertionError("background should be preferred")

        async def background(self, subject, *, timeout=30.0):
            return Findings(
                subject=subject,
                summary="It was built in 1931.",
                sources=[ResearchSource(title="history.org", url="https://h.org")],
            )

    text = _format_stories(await research_background([story], Provider()))
    assert "Lead body." in text
    assert "BBC reports (Bridge shut): The unions object." in text
    assert "BACKGROUND: It was built in 1931." in text
    assert "history.org" in text
    assert "Same outlet again." not in text
    assert "Whole issue." not in text


async def test_an_email_subject_never_reaches_a_search_engine():
    """Rule 5. A story carried only by mail goes without background."""
    asked: list[str] = []

    class Provider:
        async def research(self, subject, *, timeout=30.0):
            asked.append(subject)
            return Findings(subject=subject)

    mail = _item("A Friend", "Private subject line", "b", SourceType.EMAIL)
    mixed = _story(mail, _item("BBC", "Public headline", "b"))
    await research_background([mixed, _story(mail, cluster_id="c2")], Provider())
    assert asked == ["Public headline"]


async def test_no_research_provider_costs_the_background_only():
    stories = [_story(_item("BBC", "t", "b"))]
    assert await research_background(stories, None) == stories


def test_an_excerpt_ends_at_a_sentence():
    body = "One thing happened today. " * 20
    assert _excerpt(body, 200).endswith("today.")
    assert _excerpt("short", 200) == "short"
    assert len(_excerpt("x" * 500, 200)) == 200


# ── The deepening pass ────────────────────────────────────────────────


class _Rewrites:
    def __init__(self, turns: list[Turn] | None) -> None:
        self.turns = turns
        self.prompts: list[str] = []

    async def complete(self, system, prompt, **_):
        self.prompts.append(prompt)
        if self.turns is None:
            raise RuntimeError("no")
        return json.dumps(script_chain._turns_to_json(self.turns))


async def _deepen(llm, turns, worth=(Segment.WORLD,)):
    return await _deepen_thin_segments(
        llm=llm,
        turns=turns,
        outline={"segments": []},
        source_data="source",
        plan={Segment.INBOX: 100, Segment.WORLD: 400},
        worth_deepening=list(worth),
        date="Tuesday, 22 December 2026",
    )


async def test_a_thin_segment_is_replaced_where_it_stood():
    draft = (
        _turns(Segment.INBOX, 100)
        + _turns(Segment.WORLD, 100)
        + _turns(Segment.SIGN_OFF, 10)
    )
    richer = _turns(Segment.WORLD, 400, "ABAB")
    out = await _deepen(_Rewrites(richer), draft)
    assert [t.segment for t in out] == (
        [Segment.INBOX] * 2 + [Segment.WORLD] * 4 + [Segment.SIGN_OFF] * 2
    )


@pytest.mark.parametrize(
    "rewrite",
    [
        None,
        _turns(Segment.WORLD, 60),
        _turns(Segment.WORLD, 400, "A"),
        _turns(Segment.INBOX, 400),
    ],
    ids=["failed", "shorter", "one voice", "wrong segment"],
)
async def test_a_rewrite_that_does_not_help_leaves_the_draft(rewrite):
    draft = _turns(Segment.WORLD, 100)
    assert await _deepen(_Rewrites(rewrite), draft) == draft


async def test_a_segment_is_left_alone_when_long_enough_or_without_material():
    """Asking for more words about nothing is asking for invention (rule 3)."""
    llm = _Rewrites(_turns(Segment.WORLD, 900))
    await _deepen(llm, _turns(Segment.WORLD, 390))
    await _deepen(llm, _turns(Segment.WORLD, 50), worth=())
    assert llm.prompts == []


# ── Choosing between draft and revision ───────────────────────────────


def _script(words: int) -> list[Turn]:
    return _turns(Segment.WORLD, words)


@pytest.mark.parametrize(
    ("draft", "revised", "usable"),
    [
        (400, 420, True),  # both short: the old rule threw this away
        (400, 300, False),  # short, and shorter still
        (1000, 1000, True),
        (1500, 1400, True),  # both long, and closer
        (1300, 1600, False),
        (900, 0, False),
    ],
)
def test_a_revision_is_judged_against_the_draft_it_replaces(draft, revised, usable):
    new = _script(revised) if revised else []
    assert _is_usable_revision(new, _script(draft), 1000, [Segment.WORLD]) is usable


def test_the_word_plan_adds_up_whatever_is_switched_off():
    for kept in (list(Segment), [Segment.COLD_OPEN, Segment.WORLD]):
        plan = word_plan(1000, kept)
        assert list(plan) == kept
        assert abs(sum(plan.values()) - 1000) <= len(kept)


# ── Saying so ─────────────────────────────────────────────────────────


def test_a_short_briefing_is_reported_only_on_a_day_with_news(caplog):
    manifest = SimpleNamespace(duration_ms=186_500)
    news = [_story(_item("BBC", "t", "b"))]

    def warned(turns, stories) -> bool:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            _warn_if_short(manifest, turns, stories, BriefingLength.STANDARD, None)
        return any("short briefing" in r.message for r in caplog.records)

    assert warned(_script(400), news)
    assert not warned(_script(400), [])
    assert not warned(_script(5000), news)
