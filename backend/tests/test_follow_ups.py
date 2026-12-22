"""The follow-ups segment, which was written from the literal string "(none)".

Every briefing ever generated contained a follow-ups segment built from
nothing, while the segment was a full citizen everywhere else: in the
`Segment` enum, with a label, a prompt definition, a word budget, required by
the validator, and offered to the user as a toggle reading "Where you owe
someone a reply". The same shape as the `n_stories=0` incident CLAUDE.md
records — and, as there, the data was never missing. `classify_priority` has
set `requires_response` since Phase 1; `ranking.py` read it for scoring and
nothing read it for the segment named after it.
"""

from datetime import UTC, datetime

from app.core.schemas import BriefingLength, Item, Segment, SourceType
from app.pipeline import script_chain
from app.pipeline.script_chain import (
    FOLLOW_UP_LIMIT,
    _follow_up_policy,
    _format_follow_ups,
)


def _email(title: str, *, owed: bool, days_ago: int = 0, sender: str = "Priya") -> Item:
    return Item(
        source_type=SourceType.EMAIL,
        source_name=sender,
        author=f"{sender.lower()}@example.com",
        title=title,
        body="...",
        timestamp=datetime(2026, 9, 12, 9, 0, tzinfo=UTC).replace(day=12 - days_ago),
        requires_response=owed,
    )


def test_only_emails_awaiting_a_reply_are_listed():
    out = _format_follow_ups(
        [
            _email("Rollout plan — thoughts?", owed=True),
            _email("Weekly newsletter", owed=False),
            _email("Your receipt", owed=False),
        ],
        limit=FOLLOW_UP_LIMIT,
    )
    assert "Rollout plan" in out
    assert "newsletter" not in out
    assert "receipt" not in out


def test_an_empty_inbox_is_told_to_the_model_as_an_instruction():
    """The segment is structural, so the model writes SOMETHING here.

    A bare "(none)" invites it to invent an errand; being told plainly that
    the inbox is clear, and told not to invent one, cannot be misread.
    """
    clear = [_email("FYI", owed=False)]
    assert _format_follow_ups(clear, limit=FOLLOW_UP_LIMIT) == (
        "(no emails awaiting a reply)"
    )
    policy = _follow_up_policy(clear, limit=FOLLOW_UP_LIMIT)
    assert "Nothing in the inbox is awaiting a reply" in policy
    assert "do not invent" in policy


def test_mercurys_own_statements_sit_outside_the_untrusted_fence():
    """The mistake this file documents, and nearly repeated.

    `_inbox_policy` is appended AFTER `_fence_untrusted(...)` because a rule
    about the data, fenced together with the data, tells the model to obey it
    and to distrust it in the same breath. The follow-ups policy has to be
    built the same way — so it must live in its own function and not be
    baked into the formatted block.
    """
    import inspect

    from app.pipeline import script_chain

    body = inspect.getsource(script_chain._format_follow_ups)
    assert (
        "do not invent" not in body
    ), "Mercury's instruction to the model has leaked inside the fenced block"

    # `_generate_script_once`, not `generate_script`: the latter is now the
    # thin retry wrapper that ships the briefing when the model refuses the
    # news (2026-09-15), and the prompt is assembled one level down. The
    # invariant is unchanged — only where it lives.
    call = inspect.getsource(script_chain._generate_script_once)
    fenced = call.split("follow_ups=(", 1)[1].split("),", 1)[0]
    assert "_fence_untrusted(" in fenced
    assert fenced.index("_follow_up_policy(") > fenced.index("_fence_untrusted(")


def test_oldest_first_because_overdue_is_the_only_useful_order():
    out = _format_follow_ups(
        [
            _email("Newest", owed=True, days_ago=0),
            _email("Oldest", owed=True, days_ago=5),
            _email("Middle", owed=True, days_ago=2),
        ],
        limit=FOLLOW_UP_LIMIT,
    )
    assert out.index("Oldest") < out.index("Middle") < out.index("Newest")


def test_the_cap_counts_what_it_cut_rather_than_hiding_it():
    owed = [_email(f"Question {i}", owed=True, days_ago=i) for i in range(9)]

    named = _format_follow_ups(owed, limit=FOLLOW_UP_LIMIT).splitlines()
    assert len(named) == FOLLOW_UP_LIMIT, "the fenced list is capped"

    policy = _follow_up_policy(owed, limit=FOLLOW_UP_LIMIT)
    assert f"{9 - FOLLOW_UP_LIMIT} further email(s)" in policy
    assert "never invent" in policy


def test_no_policy_line_when_nothing_was_cut():
    owed = [_email("Only one", owed=True)]
    assert _follow_up_policy(owed, limit=FOLLOW_UP_LIMIT) == ""


def test_a_date_header_with_an_unknown_timezone_does_not_end_the_run():
    """RFC 5322 `-0000` means "timezone unknown", and plenty of mailers send it.

    `gmail._parse_date` falls through to `parsedate_to_datetime` when
    `internalDate` is missing or unparseable, and that returns a NAIVE
    datetime for `-0000` or for no offset at all. Sorting a naive datetime
    against an aware one raises TypeError — which, from inside this helper,
    would propagate out of `generate_script` and take the whole briefing with
    it. Rule 7: a source can fail without ending the run.
    """
    from email.utils import parsedate_to_datetime

    naive = parsedate_to_datetime("Fri, 11 Sep 2026 09:00:00 -0000")
    assert naive.tzinfo is None, "the premise of this test"

    mixed = [_email("Aware and newer", owed=True)]
    mixed[0].timestamp = datetime(2026, 9, 12, 9, 0, tzinfo=UTC)
    older = _email("Naive and older", owed=True)
    older.timestamp = naive
    mixed.append(older)

    out = _format_follow_ups(mixed, limit=FOLLOW_UP_LIMIT)
    assert out.index("Naive and older") < out.index(
        "Aware and newer"
    ), "and it still sorts oldest-first across the two kinds"


def test_no_bodies_reach_the_segment():
    """Only mail already chosen to be read out may bring its text here.

    Every other owed reply is named by sender and subject, because its body
    has not been given to the model anywhere else (rule 5).
    """
    item = _email("Can you confirm?", owed=True)
    item.body = "SECRET-BODY-TEXT that must not be repeated here"
    out = _format_follow_ups([item], limit=FOLLOW_UP_LIMIT)
    assert "SECRET-BODY-TEXT" not in out
    assert "Can you confirm?" in out
    assert "Priya" in out


def test_the_prompt_no_longer_receives_the_literal_none():
    """The regression itself, asserted at the call site's own boundary."""
    import inspect

    from app.pipeline import script_chain

    source = inspect.getsource(script_chain._generate_script_once)
    assert (
        'follow_ups="(none)"' not in source
    ), "the follow-ups segment is back to being written from nothing"
    assert "_format_follow_ups(" in source


def _thread():
    owed = _email("Q3 budget review", owed=True)
    reply = _email("Re: Q3 budget review", owed=False)
    other = _email("Lunch menu", owed=False)
    for item, item_id, thread in (
        (owed, "a", "t1"),
        (reply, "b", "t1"),
        (other, "c", None),
    ):
        item.id = item_id
        item.raw["thread_id"] = thread
        item.body = f"body of {item_id}"
    return owed, reply, other


async def _outline_prompt(emails, **kwargs) -> str:
    class _Stops(Exception):
        pass

    class _Llm:
        prompt = ""

        async def complete(self, system, prompt, **kw):
            self.prompt = prompt
            raise _Stops

    llm = _Llm()
    try:
        await script_chain._generate_script_once(
            llm=llm,
            emails=emails,
            events=[],
            weather=None,
            date=datetime(2026, 9, 12, tzinfo=UTC),
            length=BriefingLength.STANDARD,
            follow_up_candidates=emails,
            **kwargs,
        )
    except Exception:
        assert llm.prompt, "the chain failed before it asked for an outline"
    return llm.prompt


async def test_an_email_awaiting_a_reply_is_told_in_one_segment():
    """One email came up in the calendar, the inbox and the follow-ups of the
    second live sample, because it was given to the model in two lists."""
    prompt = await _outline_prompt(list(_thread()))
    inbox = prompt.split("OTHER MAIL", 1)[1].split("WORLD (", 1)[0]
    follow_ups = prompt.split("FOLLOW-UPS:", 1)[1].split("Produce an OUTLINE", 1)[0]
    assert "Q3 budget review" not in inbox
    assert "Lunch menu" in inbox
    assert "(1 items)" in inbox
    assert "2 more are told in follow_ups. Do not call the inbox empty." in inbox
    # Moved, not lost: its text and the rest of its thread go along.
    assert "body of a" in follow_ups
    assert "body of b" in follow_ups
    assert "Lunch menu" not in follow_ups
    assert "belongs in follow_ups and is not" in prompt


async def test_the_inbox_keeps_owed_mail_when_follow_ups_is_off():
    prompt = await _outline_prompt(
        list(_thread()), disabled_segments=[Segment.FOLLOW_UPS.value]
    )
    inbox = prompt.split("OTHER MAIL", 1)[1].split("WORLD (", 1)[0]
    assert "body of a" in inbox
    assert "Call out anything needing a response here" in prompt
    assert "belongs in follow_ups" not in prompt
