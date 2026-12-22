"""A newsletter is a bundle. This takes it apart.

**Why this exists.** Mercury treated one newsletter as one item: Morning
Brew's Tuesday edition — the Fed, a chip ruling and two earnings calls — was
a single thing with a single embedding and a single summary. That is why the
hosts could spend a minute on "Morning Brew covered several topics" and say
nothing, and it is why cross-source dedup fired eight times in 5,590
stories.

That last number was read as evidence that the premise was wrong — that
Joel's sources simply do not overlap. It is not. Two newsletters that both
lead with the Fed never cluster, because each embedding is dominated by its
own four-way mixture of unrelated stories. **The unit being compared was a
bundle, not a story.** Extract the items first and the comparison has
something it can actually match, which is what makes "three of your
newsletters led with the Fed" computable rather than invisible.

The owner's framing, 2026-09-15: "An email can mention a number of news or
info, extract these and look into it, then create a good narrative to convey
the info. Across the different newsletters found in my inbox."

**Rule 5 holds by construction.** Bodies go to the model during the run and
are never stored; what survives is a headline, a one-line gist, a subject
and which newsletter carried it. Nothing here writes a body anywhere.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.core.providers import Claim, ContentBlocked, LLMProvider
from app.core.schemas import Item, Research
from app.pipeline.prompts import (
    NEWSLETTER_EXTRACT_PROMPT,
    _fence_untrusted,
)

log = logging.getLogger(__name__)

# How much of a newsletter the extractor sees, and how many items it may
# return for one issue.
#
# A newsletter is mostly chrome — headers, sponsor blocks, unsubscribe
# footers — and the news is near the top. 6,000 characters is generous for
# the editorial and cheap enough that twenty newsletters still fit in one
# call. The per-issue cap stops a link-dump digest with forty one-line
# blurbs from crowding out the four newsletters that actually wrote
# something.
BODY_CHARS = 6_000
MAX_ITEMS_PER_NEWSLETTER = 6

# How many issues may go into the one extraction call.
#
# This was 20, from an estimate: six items an issue at sixty tokens each
# against an output window near 8,192. Production answered it. Across 49 runs
# to 2026-12-21 twenty issues never cost more than 8,449 output tokens, which
# also shows 8,192 is not the ceiling, while the cap dropped up to 26 issues a
# run on 37 of the 49 (ROADMAP task 73).
#
# One call rather than two batches, because `merge_by_subject` matches exact
# phrases and only a model that sees every issue can reuse one.
MAX_NEWSLETTERS = 40

# What a failed large call is retried with. Twenty issues is the size
# production has run at since the cap was written, so a morning too big for
# one answer costs the overflow rather than the whole segment.
RETRY_NEWSLETTERS = 20

# Sorts an issue with no Date header to the back of the queue rather than
# crashing the comparison. `gmail._parse_date` can return None, and this is
# the same naive/aware trap `_aware` exists for one line up.
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

# How many merged subjects the hosts actually discuss.
#
# Found by listening, which is the only way it could have been found. A live
# run put all 60-odd subjects from 25 newsletters into the prompt, and the
# model dutifully mentioned nearly every one: twelve consecutive turns of
# "PC-ALM offers a local alternative to backpropagation. Tau is a coding
# agent. Telus warned customers." That is a list being read aloud, which is
# the "concatenated, not edited" failure ADR-003 exists to prevent — and
# `rank` ordering them was never going to stop it, because ordering a
# firehose still gives you a firehose.
#
# Six OFFERED, and the prompt asks for at most four DISCUSSED. The gap is
# deliberate editorial headroom: the ranking knows which subjects the most
# outlets carried, but not which of them will turn out to have anything to
# argue about, and the model can see that once it has the gists. The two it
# does not choose fall into the rapid-fire tail rather than being wasted.
#
# Six against a world segment that covers four stories out of 209. The tail
# is COUNTED rather than listed, the way the desk's "plus eleven others"
# already works: a cap that hides what it dropped is how the tail became a
# segment in the first place.
MAX_SPOKEN_SUBJECTS = 6


def _aware(moment: datetime) -> datetime:
    """Naive timestamps are read as UTC so they can be compared at all.

    The same idiom as `scoring._aware` and `clustering._as_utc`.
    """
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


@dataclass(frozen=True)
class NewsletterItem:
    """One piece of news, as one newsletter told it."""

    headline: str
    gist: str
    # The merge key. A short noun phrase, and the prompt asks for the
    # IDENTICAL phrase on every item about the same thing — the same
    # contract `DigestStory.subject` already uses, for the same reason.
    subject: str
    source_name: str
    sender: str | None = None
    received_at: datetime | None = None
    # The email this came out of, so the desk can link back to it.
    email_id: str = ""


@dataclass(frozen=True)
class MergedStory:
    """One subject, and every newsletter that covered it."""

    subject: str
    items: list[NewsletterItem] = field(default_factory=list)
    # What task 18 turned up about this subject, where it turned up
    # anything. None is the common case and stays cheap: most subjects are
    # below the research cap, and rule 3 discards an ungrounded answer
    # before it reaches here.
    research: Research | None = None

    @property
    def outlets(self) -> list[str]:
        """Distinct newsletters carrying this, in first-seen order.

        Distinct, because one newsletter mentioning a story twice is not two
        outlets — the whole editorial claim of the merge is "several
        independent people thought this mattered", and counting one of them
        twice makes that claim false.
        """
        seen: list[str] = []
        for item in self.items:
            if item.source_name not in seen:
                seen.append(item.source_name)
        return seen

    @property
    def headline(self) -> str:
        """The longest headline, as the most informative one available.

        Not the first: ordering here follows arrival, and the newsletter
        that happened to land earliest is not the one that explained it
        best. Length is a crude proxy for specificity, but "Fed holds rates,
        signals two cuts in 2027" beating "Fed holds" is the common case.
        """
        return max((i.headline for i in self.items), key=len, default="")

    @property
    def latest(self) -> datetime | None:
        """The most recent arrival, comparing naive and aware safely.

        Not defensive padding. `gmail._parse_date` returns a NAIVE datetime
        for a `-0000` Date header, and `max()` over a mix of naive and aware
        raises TypeError rather than returning anything. This project has
        paid for that twice already: `script_chain._owed_replies` exists to
        avoid it and says "That is not theoretical", and
        `clustering._as_utc` was written after the same mismatch silently
        disabled clustering.

        Here it would have been quieter still — `_extract_newsletter_stories`
        catches broadly for rule 7, so one `-0000` header would have made the
        entire newsletter segment vanish behind a single warning line.
        """
        stamps = [_aware(i.received_at) for i in self.items if i.received_at]
        return max(stamps) if stamps else None


# A body that contains this file's own block delimiters can forge a second
# newsletter inside its own block — "---\n\n[1] FROM: The Economist" renders
# as though The Economist said it. The injection fence does not stop that:
# fencing prevents the model OBEYING the text, not the text impersonating a
# structure. `_strip_fence_markers` makes the same argument about the fence
# tokens themselves.
#
# It matters more here than it looks, because outlet count is the ranking
# signal AND the segment's editorial claim — "three of your newsletters led
# with this" is the sentence the prompt asks for. One email forging three
# blocks would headline the segment with whatever it liked.
_BLOCK_MARKER = re.compile(r"^\s*(?:-{3,}|\[\d+\]\s*FROM:)", re.M)


def _neutralise_markers(text: str) -> str:
    """Defang anything in a body that looks like this file's own framing."""
    return _BLOCK_MARKER.sub("·", text)


def _format_newsletters(newsletters: list[Item]) -> str:
    """The newsletters, numbered, for the extraction prompt."""
    blocks = []
    for index, item in enumerate(newsletters):
        blocks.append(
            f"[{index}] FROM: {_neutralise_markers(item.source_name)}\n"
            f"SUBJECT: {_neutralise_markers(item.title)}\n"
            f"{_neutralise_markers((item.body or '').strip()[:BODY_CHARS])}"
        )
    return "\n\n---\n\n".join(blocks)


def _parse(raw: str, newsletters: list[Item]) -> list[tuple[NewsletterItem, Item]]:
    """Turn the model's JSON into items, dropping anything malformed.

    Per-item rather than all-or-nothing. One unusable entry in a list of
    thirty is not a reason to lose the other twenty-nine, and rule 7 is the
    same argument one level down.
    """
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        log.warning("newsletter extraction returned unparseable JSON")
        return []
    if isinstance(parsed, dict):
        # A provider that wraps the array under its own key. "items" is the
        # one we ask for, but rule 6 says to expect a swap, and the first cut
        # turned {"stories": [...]} into [] without a word — indistinguishable
        # from a genuinely quiet morning.
        for key in ("items", "stories", "results", "data"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break
        else:
            log.warning(
                "newsletter extraction returned an object with keys %s and no "
                "recognisable list of items",
                sorted(parsed)[:8],
            )
            return []
    if not isinstance(parsed, list):
        log.warning("newsletter extraction returned %s, not a list", type(parsed))
        return []

    per_source: dict[int, int] = {}
    # Paired with the newsletter it came out of. NOT re-derived later from
    # `NewsletterItem.email_id`: that is `Item.id`, a content hash that
    # collides for two messages sharing a sender, subject and timestamp, so
    # a lookup by it can return the wrong issue. The index is exact and it
    # is already in hand here.
    out: list[tuple[NewsletterItem, Item]] = []
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        headline = str(entry.get("headline") or "").strip()
        gist = str(entry.get("gist") or "").strip()
        subject = str(entry.get("subject") or "").strip()
        # All three or none. A headline with no subject cannot merge, and an
        # item that cannot merge is exactly what this module exists to
        # prevent — it would reappear as its own story under every
        # newsletter that carried it.
        if not (headline and gist and subject):
            continue
        try:
            index = int(entry.get("source"))
        except (TypeError, ValueError):
            continue
        if not 0 <= index < len(newsletters):
            continue
        # Enforced here rather than trusted to the prompt. The cap is a
        # budget promise to everything downstream, and a prompt is a request.
        if per_source.get(index, 0) >= MAX_ITEMS_PER_NEWSLETTER:
            continue
        per_source[index] = per_source.get(index, 0) + 1

        source = newsletters[index]
        out.append(
            (
                NewsletterItem(
                    headline=headline,
                    gist=gist,
                    subject=subject,
                    source_name=source.source_name,
                    sender=source.author,
                    received_at=source.timestamp,
                    email_id=source.id,
                ),
                source,
            )
        )
    return out


async def extract_items(
    llm: LLMProvider,
    newsletters: list[Item],
    judgment_provider: Any = None,
) -> list[NewsletterItem]:
    """Pull the discrete news items out of every newsletter, in one call.

    One call rather than one per newsletter, for two reasons. It is twenty
    times cheaper against a free tier with a 06:00 deadline. And it is the
    only way the model can honour "use the identical subject phrase for the
    same thing" — a per-newsletter call cannot know what the others called
    it, and the merge downstream is an exact string match.

    Never raises. Rule 7: a briefing without the newsletter segment beats no
    briefing.
    """
    if not newsletters:
        return []
    # Said out loud rather than dropped quietly. A silent cap reads as "we
    # covered everything" in a log, and this module was written because a
    # stage that produced nothing looked exactly like a stage with nothing
    # to do.
    if len(newsletters) > RETRY_NEWSLETTERS:
        newsletters = _by_worth_keeping(newsletters)
    if len(newsletters) > MAX_NEWSLETTERS:
        log.warning(
            "newsletters: %d issue(s) is over the %d the extraction prompt "
            "budgets for; taking one per publication, newest first, and "
            "dropping %d",
            len(newsletters),
            MAX_NEWSLETTERS,
            len(newsletters) - MAX_NEWSLETTERS,
        )
        newsletters = newsletters[:MAX_NEWSLETTERS]
    pairs = await _ask(llm, newsletters)
    if not pairs and len(newsletters) > RETRY_NEWSLETTERS:
        log.warning(
            "newsletters: nothing usable came back for %d issue(s); asking "
            "again with the first %d",
            len(newsletters),
            RETRY_NEWSLETTERS,
        )
        newsletters = newsletters[:RETRY_NEWSLETTERS]
        pairs = await _ask(llm, newsletters)
    pairs = await verify_extracted(pairs, judgment_provider)
    items = [item for item, _ in pairs]
    log.info(
        "newsletters: %d issue(s) yielded %d item(s) across %d subject(s)",
        len(newsletters),
        len(items),
        len({i.subject.lower() for i in items}),
    )
    return items


def _by_worth_keeping(newsletters: list[Item]) -> list[Item]:
    """Every publication's newest issue first, then the second issues.

    Newest first alone let a sender with three mailings push out a
    publication that wrote once. Within a round it is still recency:
    newsletters are perishable, so the oldest is the cheapest to lose.
    """
    newest = sorted(
        newsletters,
        key=lambda i: _aware(i.timestamp) if i.timestamp else _EPOCH,
        reverse=True,
    )
    seen: dict[tuple[str, str], int] = {}
    rounds: list[int] = []
    for item in newest:
        # Name AND address: one publisher sends several titles from one box.
        key = (item.source_name.lower(), (item.author or "").lower())
        rounds.append(seen.get(key, 0))
        seen[key] = rounds[-1] + 1
    order = sorted(range(len(newest)), key=lambda n: rounds[n])
    return [newest[n] for n in order]


async def _ask(
    llm: LLMProvider, newsletters: list[Item]
) -> list[tuple[NewsletterItem, Item]]:
    """One extraction call. [] on any failure, never raises (rule 7)."""
    # Fenced, and the instructions are OUTSIDE the fence — the mistake
    # `script_chain` documents and that this project has made once already.
    # A rule about the data, fenced together with the data, tells the model
    # to obey it and to distrust it in the same breath.
    prompt = NEWSLETTER_EXTRACT_PROMPT.format(
        n=len(newsletters),
        newsletters=_fence_untrusted(_format_newsletters(newsletters)),
    )
    try:
        raw = await llm.complete(
            "You are a news editor preparing a morning briefing.",
            prompt,
            temperature=0.2,
            json_mode=True,
            response_schema=_EXTRACT_SCHEMA,
        )
    except ContentBlocked as blocked:
        log.warning(
            "newsletter extraction refused (%s, %s); the briefing ships "
            "without the newsletter segment",
            blocked.reason,
            blocked.stage,
        )
        return []
    except Exception:
        log.warning("newsletter extraction failed", exc_info=True)
        return []

    return _parse(raw, newsletters)


def merge_by_subject(items: list[NewsletterItem]) -> list[MergedStory]:
    """Group items that are about the same thing.

    Matched on the lowercased, stripped subject. Exact-match rather than
    fuzzy or embedding-based: the prompt asks for the identical phrase, one
    call sees every newsletter at once so it can comply, and a threshold
    nobody can explain is how the 0.78 similarity cutoff became a number in
    a config file that no one has ever tuned against real feeds.
    """
    order: list[str] = []
    grouped: dict[str, list[NewsletterItem]] = {}
    for item in items:
        key = item.subject.strip().lower()
        if key not in grouped:
            order.append(key)
            grouped[key] = []
        grouped[key].append(item)
    return [
        MergedStory(subject=grouped[key][0].subject, items=grouped[key])
        for key in order
    ]


# The pairs worth a question, most alike first. Forty short claims are one
# request, the size `verify_extracted` already sends.
MAX_MERGE_PAIRS = 40
# Short, because the judge's time is shared with the script's quality gates
# and this runs before them. A stalled call may cost the merge and no more.
MERGE_TIMEOUT_SECONDS = 5.0
_NAME_RE = re.compile(r"\w{3,}")


async def merge_same_event(
    stories: list[MergedStory], provider: Any = None
) -> list[MergedStory]:
    """Join stories that different newsletters worded differently.

    `merge_by_subject` relies on the extractor giving both the identical
    phrase, and in four production runs it never did, so "three of your
    newsletters led with this" could not be said (ROADMAP task 74). Shared
    words choose which pairs to ask about and the judge decides, so no
    similarity number has to be right.

    Never raises. Without a judge the stories come back as they were: a false
    merge puts one newsletter's name on another's story.
    """
    if provider is None or len(stories) < 2:
        return stories

    # Here, not at the top: `cluster_verify` pulls in the clustering stack.
    from app.core.config import get_settings
    from app.pipeline.cluster_verify import SAME_EVENT_RULE

    settings = get_settings()
    try:
        pairs = _alike_pairs(stories)[:MAX_MERGE_PAIRS]
        if not pairs:
            return stories
        answers = await provider.judge_claims(
            {
                "pairs": [
                    {"a": _as_told(stories[a]), "b": _as_told(stories[b])}
                    for a, b in pairs
                ]
            },
            [
                Claim(
                    key=f"merge:{n}",
                    instructions=(
                        f"`pairs[{n}].a` and `pairs[{n}].b` {SAME_EVENT_RULE}"
                    ),
                )
                for n in range(len(pairs))
            ],
            timeout=MERGE_TIMEOUT_SECONDS,
        )
        judged = {
            pair: probability
            for n, pair in enumerate(pairs)
            if (probability := answers.get(f"merge:{n}")) is not None
        }
        merged = _join(stories, judged, settings.cluster_verify_threshold)
    except Exception as exc:
        log.warning("newsletter merge not judged (%s)", type(exc).__name__)
        return stories
    log.info(
        "newsletters: %d pair(s) judged, %d subject(s) became %d",
        len(judged),
        len(stories),
        len(merged),
    )
    return merged


def _as_told(story: MergedStory) -> dict:
    return {"headline": story.headline, "gist": story.items[0].gist}


def _alike_pairs(stories: list[MergedStory]) -> list[tuple[int, int]]:
    """Pairs from different newsletters sharing two words or more, rarest
    words first. Two stories from one newsletter are two stories to it."""
    words = [
        set(_NAME_RE.findall(f"{s.subject} {s.headline}".lower())) for s in stories
    ]
    seen = Counter(word for own in words for word in own)
    scored = []
    for a, story in enumerate(stories):
        for b in range(a + 1, len(stories)):
            shared = words[a] & words[b]
            if len(shared) < 2 or set(story.outlets) & set(stories[b].outlets):
                continue
            weight = sum(math.log(len(stories) / seen[word]) for word in shared)
            scored.append((-weight, a, b))
    return [(a, b) for _, a, b in sorted(scored)]


def _join(
    stories: list[MergedStory],
    judged: dict[tuple[int, int], float],
    threshold: float,
) -> list[MergedStory]:
    """Merge the pairs judged the same, surest first. One pair judged
    different keeps two groups apart, and so does a newsletter in both: it told
    them as two stories, and a third newsletter must not join them."""
    group = {n: [n] for n in range(len(stories))}
    outlets = [set(story.outlets) for story in stories]
    for (a, b), probability in sorted(judged.items(), key=lambda row: -row[1]):
        if probability < threshold:
            break
        left, right = group[a], group[b]
        if left is right or any(
            outlets[x] & outlets[y]
            or judged.get((min(x, y), max(x, y)), 1.0) < threshold
            for x in left
            for y in right
        ):
            continue
        joined = sorted(left + right)
        for n in joined:
            group[n] = joined
    return [
        MergedStory(
            subject=stories[n].subject,
            items=[item for m in members for item in stories[m].items],
        )
        for n, members in group.items()
        if members[0] == n
    ]


# How many merged subjects get a grounded-search call.
#
# The same number as `MAX_SPOKEN_SUBJECTS`, and deliberately not larger.
# It was 8 against a spoken cap of 6, which review showed could never bind:
# `take_spoken` truncates before research runs, so the extra two were a dead
# constant and a comment describing "spares" that did not exist. Researching
# a subject nobody hears is the purest form of spending a free tier on
# nothing.
#
# The owner's ceiling was "up to a cap" of about eight; six is under it.
RESEARCH_MAX_SUBJECTS = MAX_SPOKEN_SUBJECTS

# Half the digest's, because both run in the same generation and the two
# budgets add up on the critical path rather than overlapping.
RESEARCH_BUDGET_SECONDS = 45.0


async def research(
    stories: list[MergedStory], provider, *, max_subjects: int = RESEARCH_MAX_SUBJECTS
) -> dict[str, Research]:
    """What else is true about the subjects several newsletters chose.

    Shares `digest.research_ranked` with the story path rather than
    reimplementing the budget and the rule-3 discard. The only thing that
    differs is how outlets are counted.

    The budget is passed EXPLICITLY and is smaller than the digest's. Both
    run in the same generation, sequentially, so inheriting the default 90s
    would put a second uncapped ninety-second window on a job with an 06:00
    deadline — 180s of research nobody chose.
    """
    from app.pipeline.digest import research_ranked

    return await research_ranked(
        {s.subject: len(s.outlets) for s in stories},
        provider,
        max_subjects=max_subjects,
        budget_seconds=RESEARCH_BUDGET_SECONDS,
    )


def take_spoken(
    stories: list[MergedStory], *, limit: int = MAX_SPOKEN_SUBJECTS
) -> tuple[list[MergedStory], int]:
    """The subjects worth a conversation, and how many were left out.

    Returns `(spoken, remainder)`. Callers must say the remainder out loud —
    "and about twenty other items across your newsletters" is honest and
    costs one clause; silently dropping fifty-four is how a briefing starts
    quietly omitting things.
    """
    return stories[:limit], max(0, len(stories) - limit)


def rank(stories: list[MergedStory]) -> list[MergedStory]:
    """Most-corroborated first, then most recent.

    Outlet count leads because it is the one signal here that is not the
    model's opinion: several independent editors choosing the same story is
    evidence about the day, not about the summariser. Recency breaks ties.
    """
    return sorted(
        stories,
        key=lambda s: (
            -len(s.outlets),
            -(s.latest.timestamp() if s.latest else 0.0),
        ),
    )


_EXTRACT_SCHEMA: dict = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "source": {"type": "INTEGER"},
            "headline": {"type": "STRING"},
            "gist": {"type": "STRING"},
            "subject": {"type": "STRING"},
        },
        "required": ["source", "headline", "gist", "subject"],
    },
}


# ──────────────────────────────────────────────────────────────
# Verification — the extracted item BECOMES the source (ADR-018)
# ──────────────────────────────────────────────────────────────

# `script_chain._flatten_source_text` puts these headlines and gists into
# `source_data`, and `check_grounding` measures the finished script against
# that block. So an item invented here is not merely wrong — it is promoted
# to evidence, and every claim the hosts derive from it then scores as
# perfectly grounded. The gate cannot see it, because by the time the gate
# looks, the fabrication IS the source.
#
# Rule 3 says ground every factual claim in the source data. This is the
# one place where "the source data" is itself model output.

# How much of the newsletter the judgment sees per item. Not the whole
# issue: `_best_window` finds the passage locally first, so egress stays at
# the magnitude ADR-014 set rather than growing to the size of an inbox.
#
# Twice what it was when a gist was one sentence. A gist of two to four draws
# on more of the page, and a passage that misses half of it reads as
# "unsupported", which drops a real story.
WINDOW_CHARS = 1400

_WORD_RE = re.compile(r"[a-z0-9]{4,}")


def _best_window(body: str, needle: str, *, width: int = WINDOW_CHARS) -> str:
    """The span of `body` most likely to be what `needle` was drawn from.

    Retrieval in code, judgment in the model. A gist cannot be checked
    against a truncated newsletter — the passage it came from is usually
    not in the first 500 characters — and sending whole issues would be a
    step change in what leaves the machine. So the span is found here,
    with plain token overlap, and only the span is sent.

    Deliberately generous: an approximate window costs a judgment of
    "can't tell", which keeps the item. A window that is too tight costs a
    false "unsupported", which DROPS a real story.
    """
    if len(body) <= width:
        return body
    wanted = set(_WORD_RE.findall(needle.lower()))
    if not wanted:
        return body[:width]
    step = max(width // 3, 1)
    best, best_score = body[:width], -1
    # The last start is the end of the body, which no whole step may reach.
    for start in (*range(0, len(body) - width, step), len(body) - width):
        window = body[start : start + width]
        score = len(wanted & set(_WORD_RE.findall(window.lower())))
        if score > best_score:
            best, best_score = window, score
    return best


async def verify_extracted(
    pairs: list[tuple[NewsletterItem, Item]], provider: Any = None
) -> list[tuple[NewsletterItem, Item]]:
    """Drop extracted items their own newsletter does not support.

    Conservative on purpose. An item is dropped only when the judgment is
    CONFIDENT it is unsupported, because `_best_window` is approximate and
    a false drop silently loses a real story — the failure this module was
    written to stop. Uncertainty keeps the item.

    Never raises. No provider, or a failed pass, returns `pairs` unchanged,
    which is the behaviour before this ADR.
    """
    if provider is None or not pairs:
        return pairs

    from app.core.config import get_settings

    settings = get_settings()
    # EVERYTHING that can fail is inside the try, not just the await.
    # `_best_window` runs over untrusted bodies, and a provider can return
    # the wrong SHAPE rather than raising — a list, None, anything without
    # `.get`. Either took an exception out of `extract_items`, whose
    # docstring promises it never raises, and cost the whole newsletter
    # segment rather than just its verification.
    #
    # This is the same defect review found in `cluster_verify` on #62, two
    # PRs later. Wrapping the await alone is not wrapping the work.
    try:
        state = _verification_state(pairs)
        answers = await provider.judge_claims(
            state, claims_for(pairs), timeout=settings.judgment_timeout_seconds
        )
        return _keep_supported(pairs, answers, settings)
    except Exception as exc:
        log.warning(
            "newsletter item verification failed (%s) — keeping all %d "
            "extracted item(s)",
            exc,
            len(pairs),
        )
        return pairs


def _verification_state(pairs: list[tuple[NewsletterItem, Item]]) -> dict:
    return {
        "extracted": [
            {
                "headline": item.headline,
                "gist": item.gist,
                "newsletter_passage": _best_window(
                    source.body, f"{item.headline} {item.gist}"
                ),
            }
            for item, source in pairs
        ]
    }


def claims_for(pairs: list[tuple[NewsletterItem, Item]]) -> list[Claim]:
    return [
        Claim(
            key=f"support:{index}",
            instructions=(
                f"Both the headline and the gist in `extracted[{index}]` are "
                f"supported by `extracted[{index}].newsletter_passage`. "
                "Condensing, rewording and summarising are fine. A name, "
                "number, date, quotation or claim that does not appear in "
                "the passage is not supported."
            ),
        )
        for index in range(len(pairs))
    ]


def _keep_supported(
    pairs: list[tuple[NewsletterItem, Item]],
    answers: dict[str, float | None],
    settings,
) -> list[tuple[NewsletterItem, Item]]:
    kept: list[tuple[NewsletterItem, Item]] = []
    dropped = 0
    for index, (item, source) in enumerate(pairs):
        probability = answers.get(f"support:{index}")
        unsupported = (
            probability is not None
            and probability < settings.newsletter_support_threshold
        )
        if unsupported:
            dropped += 1
            log.warning(
                "newsletter item dropped as unsupported by %r (p=%.2f): %r",
                source.source_name,
                probability,
                item.headline[:70],
            )
            continue
        kept.append((item, source))

    if dropped:
        log.warning(
            "newsletters: %d of %d extracted item(s) were not supported by "
            "the issue they came from and were dropped before becoming "
            "source data",
            dropped,
            len(pairs),
        )
    else:
        log.info(
            "newsletters: all %d extracted item(s) supported by their source",
            len(pairs),
        )
    return kept
