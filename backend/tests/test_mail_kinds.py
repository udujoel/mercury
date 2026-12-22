"""What kind of mail each message is, and what that decides (ROADMAP task 73).

From 49 production runs to 2026-12-21: `List-Unsubscribe` made a newsletter
of every job alert, sale and bill, so on the 21st 31 emails of 31 were
"newsletters" and none was read out as mail. Those 31 competed for 20 places
in the extractor by arrival time, and real issues lost.

Senders here are invented, except where a rule names a real domain.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app import cli
from app.core.log_labels import log_label
from app.core.providers import EmailJudgment
from app.core.schemas import BriefingLength, Item, Priority, SourceType
from app.ingestion import gmail, weather
from app.pipeline import newsletter_items
from app.pipeline.generate import (
    _drop_filtered_mail,
    _mail_for_reading,
    _newsletters_for_extraction,
    generate_briefing,
)
from app.pipeline.newsletter_items import (
    MAX_NEWSLETTERS,
    RETRY_NEWSLETTERS,
    extract_items,
)
from app.pipeline.triage import apply_kind, triage_emails
from app.providers.fake import FakeLLMProvider
from app.providers.fake_embeddings import FakeEmbeddingProvider
from app.providers.fake_tts import FakeTTSProvider
from app.synthesis.storage import LocalFilesystemStorage
from tests.test_automated_noise import _async, _item

LIST = {"List-Unsubscribe": "<https://example.test/u>"}


def _judgment(**kw) -> EmailJudgment:
    values = {
        "consequence": 0.0,
        "confidence": 1.0,
        "awaiting_reply": 0.0,
        "bulk": 0.9,
        "editorial": None,
        "private": None,
    }
    return EmailJudgment(**{**values, **kw})


# ── what the judge changes ────────────────────────────────────────────


def test_bulk_mail_that_is_not_a_publication_leaves_the_newsletters():
    item = _item("Shop <hello@shop.test>", "The winter sale is here", extra=LIST)
    assert _newsletters_for_extraction([item]) == [item]
    assert apply_kind(item, _judgment(editorial=0.05, private=0.1)) == "service"
    assert _newsletters_for_extraction([item]) == []


def test_a_publication_keeps_its_place_even_when_it_writes_about_money():
    item = _item("Money Weekly <hello@money.test>", "Your bank and you", extra=LIST)
    assert apply_kind(item, _judgment(editorial=0.9, private=0.9)) is None
    assert _newsletters_for_extraction([item]) == [item]
    assert _drop_filtered_mail([item]) == [item]


def test_private_mail_the_lists_missed_is_dropped(caplog):
    item = _item("Water Co <hello@water.test>", "Meter reading for Elm Street")
    assert _drop_filtered_mail([item]) == [item]
    assert apply_kind(item, _judgment(editorial=0.1, private=0.9)) == "private"
    with caplog.at_level(logging.INFO):
        assert _drop_filtered_mail([item]) == []
    assert "private judged x1" in caplog.text
    assert "Elm Street" not in caplog.text


def test_an_issue_without_list_headers_is_recognised():
    item = _item("Ada <ada@essays.test>", "Issue 12: on bridges")
    assert not item.raw["is_newsletter"]
    assert apply_kind(item, _judgment(editorial=0.9, bulk=0.9)) == "newsletter"
    assert _newsletters_for_extraction([item]) == [item]


def test_a_friends_long_letter_is_not_a_newsletter():
    item = _item("Ada <ada@friend.test>", "Thoughts on bridges")
    assert apply_kind(item, _judgment(editorial=0.9, bulk=0.1)) is None
    assert log_label(item) == "an email"


def test_a_letter_about_money_is_private_however_well_it_reads():
    item = _item("Ada <ada@friend.test>", "Thoughts on your mortgage")
    judged = _judgment(editorial=0.9, bulk=0.1, private=0.95)
    assert apply_kind(item, judged) == "private"


def test_the_judge_overrules_a_service_phrase_but_not_a_receipt():
    column = _item(
        "Econ <hello@econ.test>", "What your recent purchase says", extra=LIST
    )
    assert _newsletters_for_extraction([column]) == []
    assert apply_kind(column, _judgment(editorial=0.95)) == "newsletter"
    assert _newsletters_for_extraction([column]) == [column]
    receipt = _item("Shop <hello@shop.test>", "Order confirmation", extra=LIST)
    apply_kind(receipt, _judgment(editorial=0.95))
    assert log_label(receipt) == "an email"
    assert _newsletters_for_extraction([receipt]) == []


@pytest.mark.parametrize("extra", [LIST, None])
def test_no_answer_changes_nothing(extra):
    item = _item("Shop <hi@shop.test>", "Hello", extra=extra)
    before = dict(item.raw)
    assert apply_kind(item, _judgment()) is None
    assert item.raw == before


# ── what ingestion decides when there is no judge ─────────────────────


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("Power <noreply@clientes.edp.pt>", "Confirmação de pedido"),
        ("Tax <info@at.gov.pt>", "Newsletter 50"),
        ("Google <noreply-accounts@google.com>", "You shared some data"),
        ("Energy <hello@energy.test>", "Envio de Documento de Pagamento"),
        ("Video <hello@video.test>", "Update your payment method now"),
        ("Films <hello@films.test>", "A new device is using your account"),
    ],
)
def test_bills_and_account_mail_are_private(sender, subject):
    assert _item(sender, subject, extra=LIST).raw["is_private"]


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("Google AI <googleai-noreply@google.com>", "A new model is here"),
        ("Daily <hello@daily.test>", "Regulators frozen out as banks merge"),
        ("Diário <hello@diario.test>", "A sua fatura da luz vai subir em janeiro"),
        ("Diário <hello@diario.test>", "Fatura eletrónica: novas regras"),
        ("Money <hello@money.test>", "What if your bank has blocked your account"),
        ("Edpnews <hello@notedp.pt>", "The week in energy"),
    ],
)
def test_neighbours_of_the_private_rules_survive(sender, subject):
    assert not _item(sender, subject, extra=LIST).raw["is_private"]


@pytest.mark.parametrize(
    ("sender", "subject", "is_service"),
    [
        ("Jobs <jobalerts-noreply@board.test>", "You may be a fit", True),
        ("App <hello@app.test>", "We're updating our Terms of Service", True),
        ("Shop <hello@shop.test>", "How was your recent order?", True),
        ("Tech <hello@tech.test>", "Meta rewrites its terms of service", False),
        ("Work <hello@work.test>", "New jobs data surprises markets", False),
    ],
)
def test_service_mail_is_not_a_newsletter_without_the_judge(
    sender, subject, is_service
):
    item = _item(sender, subject, extra=LIST)
    assert (_newsletters_for_extraction([item]) == []) is is_service


@pytest.mark.parametrize(
    "subject",
    [
        "A sua fatura de dezembro",
        "Fatura eletrónica 123",
        "We've blocked your card",
        "Your card was blocked",
        "Your account is locked",
    ],
)
def test_the_same_words_in_ordinary_mail_are_private(subject):
    assert _item("Telecom <hello@telecom.test>", subject).raw["is_private"]


# ── what gets read out ────────────────────────────────────────────────


def test_only_mail_that_needs_attention_is_read_and_the_rest_is_counted():
    news = _item("Daily <hello@daily.test>", "Monday", extra=LIST)
    news.priority = Priority.HIGH
    ask = _item("Ada <ada@work.test>", "Sign-off")
    ask.priority = Priority.HIGH
    owed = _item("Bo <bo@work.test>", "Lunch")
    owed.priority, owed.requires_response = Priority.LOW, True
    sale = _item("Shop <hello@shop.test>", "Sale", extra=LIST)
    sale.raw["is_transactional"] = True
    assert _mail_for_reading([news, ask, owed, sale]) == ([ask, owed], 1)


class _Judge:
    """Answers by subject and records what it was asked."""

    def __init__(self, answers: dict[str, EmailJudgment]) -> None:
        self.answers = answers

    async def triage_emails(self, states, *, timeout=20.0):
        return [self.answers[s["subject"]] for s in states]

    async def judge_claims(self, state, claims, *, timeout=20.0):
        return {c.key: None for c in claims}


class _RecordingLLM(FakeLLMProvider):
    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def _dispatch(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return super()._dispatch(prompt)


async def test_a_morning_of_bulk_mail_still_reads_the_one_that_matters(tmp_path):
    """The 2026-12-21 morning, through `generate_briefing`: enough newsletters
    to fill every slot, one email that needs the listener, one sale, one bill."""
    papers = [
        _item(f"Paper {n} <hello@paper{n}.test>", f"Edition {n}", body, LIST)
        for n, body in enumerate(
            [
                "Rockets landed on a barge at dawn.",
                "Bakers argue about sourdough starters.",
                "A court ruled on chip exports.",
                "Whales changed their songs again.",
                "The central bank held interest rates.",
                "A bridge in Lisbon reopened to trams.",
                "Chess engines found a new opening.",
                "Vineyards moved north for cooler air.",
            ]
        )
    ]
    ask = _item("Venue <hello@venue.test>", "Your talk needs slides", extra=LIST)
    sale = _item("Shop <hello@shop.test>", "Half price kettles", extra=LIST)
    bill = _item("Water <hello@water.test>", "Meter reading", "Elm Street", LIST)
    judge = _Judge(
        {
            **{
                p.title: _judgment(consequence=0.9, editorial=0.95, private=0.0)
                for p in papers
            },
            ask.title: _judgment(consequence=2.0, editorial=0.1, private=0.1),
            sale.title: _judgment(editorial=0.05, private=0.1),
            bill.title: _judgment(consequence=3.0, editorial=0.0, private=0.95),
        }
    )

    class _Embeddings(FakeEmbeddingProvider):
        seen: list[str] = []

        async def embed(self, texts):
            self.seen.extend(texts)
            return await super().embed(texts)

    llm, embeddings = _RecordingLLM(), _Embeddings()
    await generate_briefing(
        briefing_id="2026-11-21",
        length=BriefingLength.STANDARD,
        llm=llm,
        tts=FakeTTSProvider(),
        embeddings=embeddings,
        storage=LocalFilesystemStorage(base_dir=tmp_path),
        fetch_emails=lambda **_: _async([*papers, ask, sale, bill]),
        fetch_events=lambda **_: _async([]),
        fetch_weather=lambda **_: _async(None),
        fetch_articles=lambda **_: _async([]),
        research_provider=None,
        judgment_provider=judge,
    )

    prompts = "\n".join(llm.prompts)
    assert "Your talk needs slides" in prompts
    assert "Half price kettles" not in prompts
    # Private mail is gone before anything but the judge sees it.
    assert "Elm Street" not in prompts
    assert embeddings.seen
    assert not any("Elm Street" in text for text in embeddings.seen)
    assert bill.body == ""
    extraction = next(p for p in llm.prompts if "You are reading" in p)
    assert "You are reading 8 newsletters" in extraction


async def test_triage_logs_kinds_without_naming_anyone(caplog):
    item = _item("Water Co <hello@water.test>", "Meter reading")
    with caplog.at_level(logging.INFO):
        await triage_emails([item], _Judge({item.title: _judgment(private=0.9)}))
    assert "1 judged private" in caplog.text
    assert "Water" not in caplog.text and "Meter" not in caplog.text


# ── which newsletters are read when there are too many ────────────────


def _issue(name: str, minutes_ago: int) -> Item:
    return Item(
        source_type=SourceType.EMAIL,
        source_name=name,
        title=f"{name} at {minutes_ago}",
        body="body",
        author="list@example.test",
        timestamp=datetime(2026, 12, 21, 6, tzinfo=UTC)
        - timedelta(minutes=minutes_ago),
        raw={"is_newsletter": True},
    )


class _Scripted:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def complete(
        self, system, prompt, *, temperature=0.85, json_mode=False, response_schema=None
    ) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)


ONE = '[{"source": 0, "headline": "h", "gist": "g", "subject": "s"}]'


async def test_a_publication_that_wrote_once_beats_a_senders_third_issue():
    noisy = [_issue("Noisy", n) for n in range(3)]
    quiet = [_issue(f"Quiet {n}", 100 + n) for n in range(MAX_NEWSLETTERS - 1)]
    llm = _Scripted(ONE)
    await extract_items(llm, [*noisy, *quiet])
    prompt = llm.prompts[0]
    assert all(f"FROM: {q.source_name}\n" in prompt for q in quiet)
    assert prompt.count("FROM: Noisy\n") == 1


async def test_a_large_call_that_fails_is_asked_again_smaller():
    issues = [_issue(f"Paper {n}", n) for n in range(RETRY_NEWSLETTERS + 5)]
    llm = _Scripted('[{"source": 0, "headl', ONE)
    items = await extract_items(llm, issues)
    assert [i.source_name for i in items] == ["Paper 0"]
    assert f"You are reading {RETRY_NEWSLETTERS} newsletters" in llm.prompts[1]


async def test_a_normal_call_is_not_retried():
    llm = _Scripted("[]")
    assert await extract_items(llm, [_issue("Paper", 1)]) == []
    assert len(llm.prompts) == 1


# ── what the public log may say ───────────────────────────────────────


def test_personal_mail_is_not_named_in_the_log():
    trip = _item("Air <hello@air.test>", "Boarding pass OPO to FRA")
    assert log_label(trip) == "an email"
    service = _item("Shop <hello@shop.test>", "How was your recent order?", extra=LIST)
    assert log_label(service) == "an email"
    paper = _item("Daily <hello@daily.test>", "Monday", extra=LIST)
    assert log_label(paper) == "an email"
    apply_kind(paper, _judgment(editorial=0.9))
    assert log_label(paper) == "'Monday' (Daily)"


def test_the_cli_keeps_request_urls_out_of_the_log(monkeypatch):
    """The weather request's URL is the owner's coordinates."""
    logger = logging.getLogger("httpx")
    monkeypatch.setattr(logger, "level", logging.NOTSET)
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert logger.level == logging.WARNING


async def test_a_failed_weather_request_does_not_log_the_coordinates(
    monkeypatch, caplog
):
    async def refuse(lat, lon):
        url = f"https://weather.test/?latitude={lat}&longitude={lon}"
        httpx.Response(503, request=httpx.Request("GET", url)).raise_for_status()

    monkeypatch.setattr(weather, "_fetch_live", refuse)
    assert await weather.fetch_weather(lat=12.3456, lon=65.4321) is None
    assert "503" in caplog.text
    assert "12.3456" not in caplog.text and "65.4321" not in caplog.text


# ── the fetch cap ─────────────────────────────────────────────────────


def test_a_refusal_part_way_keeps_the_mail_already_fetched(caplog):
    asked = []

    def get(message_id):
        asked.append(message_id)
        if message_id == "c":
            raise RuntimeError("rateLimitExceeded")
        return {"id": message_id}

    assert gmail._fetch_each(list("abcde"), get) == [{"id": "a"}, {"id": "b"}]
    assert asked == ["a", "b", "c"]
    assert "stopped after 2 of 5" in caplog.text
    with pytest.raises(RuntimeError):
        gmail._fetch_each(["c"], get)


async def test_the_pipeline_and_the_fetch_share_one_cap():
    import inspect

    default = inspect.signature(generate_briefing).parameters["max_messages"].default
    fetch = inspect.signature(gmail.fetch_emails).parameters["max_messages"].default
    assert default == fetch == gmail.MAX_MESSAGES > 60
    assert newsletter_items.RETRY_NEWSLETTERS < MAX_NEWSLETTERS
