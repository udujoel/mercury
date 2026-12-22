"""
Semantic email triage — the include/exclude decision (ADR-014).

Replaces the judgment half of `classify_priority` with a Jev System One
call. The heuristic stays where it is and keeps running at ingestion time:
this module OVERWRITES its verdict when a judgment arrives and leaves it
alone when one does not, so the fallback path is "do nothing" rather than a
second code path that can rot unexercised (rule 7).

Rule 5 lives here. `email_state` is the only place an `Item` is turned into
something sent to TypeSafe, and it truncates the body to BODY_CHARS. No
other module builds that dict.
"""

from __future__ import annotations

import logging

from app.core.config import get_settings
from app.core.providers import EmailJudgment, JudgmentProvider
from app.core.schemas import Item, Priority
from app.ingestion.gmail import SERVICE_SIGNAL_PREFIX

log = logging.getLogger(__name__)

# Enough for a triage judgment, not enough to be a copy of the mail. Jev is
# deciding whether the email matters, not summarising it — the summary is
# the script chain's job, and it works from the full body locally.
BODY_CHARS = 500


def email_state(item: Item) -> dict:
    """The state sent to the judgment provider for one email.

    A fixed, named set of fields rather than the whole `Item`: named JSON
    fields are what the model reads best, and an explicit allowlist means a
    field added to `Item` later cannot silently start leaving the machine.
    """
    raw = item.raw or {}
    return {
        "sender_name": item.source_name,
        "sender_address": item.author or "",
        "subject": item.title,
        "to": raw.get("to", []),
        # NOT named has_list_unsubscribe: `detect_newsletter` sets this
        # from several signals and returns a `signal` string naming which
        # one fired, so claiming the header is present would be telling the
        # model a fact that is often not true — and biasing the `bulk` Noul
        # back toward the header check it exists to replace.
        "looks_like_bulk_mail": bool(raw.get("is_newsletter")),
        "received": item.timestamp.isoformat(),
        "body_excerpt": item.body[:BODY_CHARS],
    }


def priority_for(judgment: EmailJudgment, settings=None) -> tuple[Priority, bool]:
    """Compose the three raw judgments into the pipeline's own vocabulary.

    Policy lives here, in code, rather than in the prompt — so a threshold
    can be retuned on a morning's real data without re-running inference or
    touching what the model was asked.
    """
    settings = settings or get_settings()
    if judgment.consequence >= settings.judgment_high_threshold:
        priority = Priority.HIGH
    elif judgment.consequence >= settings.judgment_medium_threshold:
        priority = Priority.MEDIUM
    else:
        priority = Priority.LOW
    requires_response = judgment.awaiting_reply > settings.judgment_awaiting_threshold
    return priority, requires_response


def apply_kind(item: Item, judgment: EmailJudgment, settings=None) -> str | None:
    """Correct what KIND of mail ingestion took this for.

    Ingestion reads headers, and `List-Unsubscribe` is on job alerts, sales
    and utility bills as much as on newspapers. In production every one of 31
    emails in a run counted as a newsletter (ROADMAP task 73). Returns what
    changed, for the log, or None.

    Written into the flags every later stage already reads, rather than a new
    one each of them would have to learn: `is_transactional` keeps mail off
    the desk and out of the newsletter extractor, `is_private` drops it.
    """
    settings = settings or get_settings()
    raw = item.raw
    editorial = judgment.editorial
    # Sent to a list as well as reading like one: a friend's long letter reads
    # like an essay, and this answer both spares mail from the private drop and
    # lets the public log name it (review of #92).
    is_publication = (
        editorial is not None
        and editorial >= settings.judgment_editorial_threshold
        and (bool(raw.get("is_newsletter")) or judgment.bulk > 0.5)
    )
    if editorial is not None:
        raw["is_publication"] = is_publication
    # A publication is never private, whatever it writes about: a money
    # newsletter is full of the words a bank uses.
    if (
        judgment.private is not None
        and judgment.private >= settings.judgment_private_threshold
        and not is_publication
    ):
        raw["is_private"] = True
        raw["private_signal"] = "judged"
        raw["is_transactional"] = True
        raw["transactional_signal"] = "private (judged)"
        return "private"
    if editorial is None:
        return None
    if raw.get("is_newsletter"):
        # The service phrases stand in for this judgment when there is none,
        # so the judgment outranks them. The older signals keep their verdict:
        # a bank stays a bank however well it writes.
        if is_publication and str(raw.get("transactional_signal") or "").startswith(
            SERVICE_SIGNAL_PREFIX
        ):
            raw["is_transactional"] = False
            raw["transactional_signal"] = None
            return "newsletter"
        if not is_publication and not raw.get("is_transactional"):
            raw["is_transactional"] = True
            raw["transactional_signal"] = "judged (not a publication)"
            return "service"
        return None
    # The other direction: an issue whose sender sets no list header reached
    # the hosts as though a person had written it. Needs a clear answer on
    # both questions, since a friend's long letter reads like an essay.
    if (
        editorial > 0.5
        and judgment.bulk > 0.5
        and not raw.get("is_transactional")
        and not item.requires_response
    ):
        raw["is_newsletter"] = True
        raw["newsletter_signal"] = "judged"
        return "newsletter"
    return None


async def triage_emails(
    items: list[Item], provider: JudgmentProvider | None
) -> list[Item]:
    """Set priority/requires_response/consequence from a judgment pass.

    Mutates and returns `items`. `provider=None` returns them untouched,
    still carrying the heuristic's verdict from ingestion.

    Never raises. A provider that blows up entirely costs the briefing its
    semantic triage, not its email segment.
    """
    if provider is None or not items:
        return items

    settings = get_settings()
    try:
        judgments = await provider.triage_emails(
            [email_state(i) for i in items],
            timeout=settings.judgment_timeout_seconds,
        )
    except Exception as exc:
        log.warning(
            "email triage failed entirely (%s) — keeping the classify_priority "
            "heuristic for all %d email(s)",
            exc,
            len(items),
        )
        return items

    # A provider that returns the wrong number of judgments would zip them
    # onto the wrong emails. Refuse rather than misattribute: a briefing
    # built on the heuristic is wrong in a known way, one built on shifted
    # judgments is wrong in a way nobody can see.
    if len(judgments) != len(items):
        log.error(
            "email triage returned %d judgment(s) for %d email(s) — discarding "
            "the whole pass rather than risk misaligning them",
            len(judgments),
            len(items),
        )
        return items

    changed = unjudged = 0
    kinds = {"private": 0, "service": 0, "newsletter": 0}
    for item, judgment in zip(items, judgments, strict=True):
        if judgment is None:
            unjudged += 1
            continue
        priority, requires_response = priority_for(judgment, settings)
        if priority != item.priority:
            changed += 1
        item.priority = priority
        item.requires_response = requires_response
        item.consequence = judgment.consequence
        kind = apply_kind(item, judgment, settings)
        if kind:
            kinds[kind] += 1

    # WARNING when nothing was judged at all. The whole-batch `except`
    # above already warns; reaching the same outcome one item at a time is
    # the same event and has to be as loud, or a 401 on every request looks
    # exactly like a quiet morning in the Actions log.
    report = log.warning if unjudged == len(items) else log.info
    report(
        "email triage: %d judged, %d fell back to the heuristic, %d priority "
        "change(s) against the heuristic",
        len(items) - unjudged,
        unjudged,
        changed,
    )
    log.info(
        "email kinds: %d taken out of the newsletters as service mail, %d "
        "recognised as a newsletter, %d judged private",
        kinds["service"],
        kinds["newsletter"],
        kinds["private"],
    )
    return items
