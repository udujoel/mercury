"""What a log line may call an item.

The repository is public, so its Actions logs are too. An article's headline
and a publication's subject line are already public; the subject of any other
email is not, and clustering used to print both alike.
"""

from __future__ import annotations

from app.core.schemas import Item, SourceType


def log_label(item: Item, chars: int = 80) -> str:
    """`'headline' (source)`, or no more than "an email" for personal mail."""
    # Named only once triage has judged it a publication. `is_newsletter` alone
    # is a guess from headers, and a boarding pass carries the same ones.
    if item.source_type is SourceType.EMAIL and (
        not item.raw.get("is_publication")
        or item.raw.get("is_transactional")
        or item.raw.get("is_private")
    ):
        return "an email"
    return f"{item.title[:chars]!r} ({item.source_name})"
