"""Stories go past the headline, and a thin script is noticed.

Every briefing from 2 December 2026 ran at under half its length, because
the hosts were given 700 characters of one article, nothing measured the
draft, and every revision was thrown away for being as short as the draft
it replaced (ROADMAP tasks 64 and 65).
"""

from __future__ import annotations

import asyncio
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
        _item("BBC", "More", "BBC follow-up."),
        _item("BBC", "More", "BBC follow-up."),
        _item("Guardian", "Commuters", "Commuters are stranded."),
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
    assert "BBC follow-up." not in text
    assert "Commuters are stranded." in text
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
    richer[0].text = "The rewritten opening."
    out = await _deepen(_Rewrites(richer), draft)
    assert out[2].text == "The rewritten opening."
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
        _turns(Segment.WORLD, 700),
    ],
    ids=["failed", "shorter", "one voice", "wrong segment", "far too long"],
)
async def test_a_rewrite_that_does_not_help_leaves_the_draft(rewrite):
    draft = _turns(Segment.WORLD, 100)
    assert await _deepen(_Rewrites(rewrite), draft) == draft


async def test_a_rewrite_that_drops_a_story_leaves_the_draft():
    draft = _turns(Segment.WORLD, 100)
    for turn in draft:
        turn.starts_story = True
    richer = _turns(Segment.WORLD, 400)
    richer[0].starts_story = True
    assert await _deepen(_Rewrites(richer), draft) == draft


async def test_a_slow_rewrite_cannot_spend_the_run(monkeypatch):
    monkeypatch.setattr(script_chain, "_DEEPEN_BUDGET_SECONDS", 0.01)

    class Slow:
        async def complete(self, system, prompt, **_):
            await asyncio.sleep(5)

    draft = _turns(Segment.WORLD, 100)
    assert await _deepen(Slow(), draft) == draft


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
        (1500, 1550, False),
        (1300, 1600, False),
        (900, 0, False),
    ],
)
def test_a_revision_is_judged_against_the_draft_it_replaces(draft, revised, usable):
    new = _script(revised) if revised else []
    assert _is_usable_revision(new, _script(draft), 1000, [Segment.WORLD]) is usable


async def test_a_revision_that_shrank_one_segment_keeps_its_other_fixes():
    """The first live run: 655 words back for 775, and every fix lost."""
    draft = _turns(Segment.INBOX, 100) + _turns(Segment.WORLD, 400)
    revised = _turns(Segment.INBOX, 100) + _turns(Segment.WORLD, 200)
    revised[0].text = revised[0].text.replace("word", "fixed")

    class Editor:
        def __init__(self):
            self.answers = [
                '{"issues": []}',
                json.dumps(script_chain._turns_to_json(revised)),
            ]

        async def complete(self, system, prompt, **_):
            self.prompt = prompt
            return self.answers.pop(0)

    editor = Editor()
    out = await script_chain._run_critique_and_revise(
        llm=editor,
        draft_turns=draft,
        source_data="s",
        budget=1000,
        segments=[Segment.INBOX, Segment.WORLD],
        date="Tuesday, 22 December 2026",
    )
    assert out[0].text.startswith("fixed")
    assert script_chain._word_count(out) == 500
    assert "Never shorten the script" in editor.prompt


async def test_an_overlong_draft_is_asked_to_come_down():
    prompts = []

    class Editor:
        async def complete(self, system, prompt, **_):
            prompts.append(prompt)
            return '{"issues": []}'

    await script_chain._run_critique_and_revise(
        llm=Editor(),
        draft_turns=_script(1700),
        source_data="s",
        budget=1000,
        segments=[Segment.WORLD],
        date="Tuesday, 22 December 2026",
    )
    assert "Bring it down to about 1000 words" in prompts[1]
    assert "Never shorten" not in prompts[1]


def test_headlines_are_only_asked_for_when_there_are_some():
    both = [Segment.COLD_OPEN, Segment.INBOX, Segment.WORLD]
    define = script_chain._segment_definitions
    assert "headlines" not in define(both, {Segment.WORLD: [], Segment.INBOX: []})
    # Switched off, but the day still had news.
    assert "headlines" not in define([Segment.COLD_OPEN], {Segment.WORLD: ["s"]})
    assert "coming up in world," in define(both, {Segment.WORLD: ["s"]})


def _merge(draft, revised, *issues):
    return script_chain._keep_fuller_segments(
        revised, draft, {"issues": [dict(turn_index=i, type=t) for i, t in issues]}
    )


def test_a_repeat_the_editor_cut_is_never_put_back():
    draft = _turns(Segment.INBOX, 400) + _turns(Segment.FOLLOW_UPS, 40)
    cut = _turns(Segment.INBOX, 200) + _turns(Segment.FOLLOW_UPS, 40)
    assert _merge(draft, cut, (0, "REPEATED")) == cut


def test_a_claim_the_editor_called_invented_is_never_put_back():
    draft = _turns(Segment.WORLD, 400) + _turns(Segment.FOLLOW_UPS, 40)
    cut = _turns(Segment.WORLD, 200) + _turns(Segment.FOLLOW_UPS, 20)
    out = _merge(draft, cut, (2, "UNGROUNDED"), (0, "FLAT"), (99, "STALE"))
    assert out == draft[:2] + cut[2:]


def test_a_segment_the_reviser_added_is_kept_in_its_place():
    draft = _turns(Segment.COLD_OPEN, 50) + _turns(Segment.WORLD, 400)
    added = _turns(Segment.SIGN_OFF, 20)
    out = _merge(draft, _turns(Segment.WORLD, 200) + added)
    assert out == draft + added


async def test_a_requested_cut_is_not_undone():
    draft = _turns(Segment.INBOX, 700) + _turns(Segment.WORLD, 1000)
    cut = _turns(Segment.INBOX, 300) + _turns(Segment.WORLD, 480)

    class Editor:
        answers = ['{"issues": []}', json.dumps(script_chain._turns_to_json(cut))]

        async def complete(self, system, prompt, **_):
            return self.answers.pop(0)

    out = await script_chain._run_critique_and_revise(
        llm=Editor(),
        draft_turns=draft,
        source_data="s",
        budget=1000,
        segments=[Segment.INBOX, Segment.WORLD],
        date="Tuesday, 22 December 2026",
    )
    assert script_chain._word_count(out) == 780


def test_the_word_plan_adds_up_whatever_is_switched_off():
    for kept in (list(Segment), [Segment.COLD_OPEN, Segment.WORLD]):
        plan = word_plan(1000, kept)
        assert list(plan) == kept
        assert abs(sum(plan.values()) - 1000) <= len(kept)


# ── Saying so ─────────────────────────────────────────────────────────


def test_a_short_briefing_is_reported_only_on_a_day_with_news(caplog):
    news = [_story(_item("BBC", "t", "b"))]

    def warned(turns, stories) -> bool:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            manifest = SimpleNamespace(duration_ms=186_500, turns=turns)
            _warn_if_short(manifest, stories, BriefingLength.STANDARD, None)
        return any("short briefing" in r.message for r in caplog.records)

    assert warned(_script(400), news)
    assert not warned(_script(400), [])
    assert not warned(_script(5000), news)
