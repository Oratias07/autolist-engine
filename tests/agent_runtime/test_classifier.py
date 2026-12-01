from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from autolist.agent_runtime.classifier import ClassifiedReply, classify_reply
from autolist.core.models import ChannelMessage, ReplyIntent
from autolist.llm.client import LLMRequest, LLMResult


def _q(value: Any = None, quote: str | None = None) -> dict[str, Any]:
    return {"value": value, "quote": quote}


def _approval(
    quote: str = "", version: Any = None, main_image: int | None = None, lifestyle: Any = None
) -> dict[str, Any]:
    return {
        "quote": quote,
        "version": version or _q(),
        "main_image": main_image,
        "lifestyle": lifestyle,
    }


def _out(intent: str = "facts", approval: Any = None, **facts: Any) -> dict[str, Any]:
    base = {k: _q() for k in ("name", "price", "sale_price", "quantity", "model", "barcode")}
    base["keywords"] = _q()
    base["item_code"] = _q()
    base["category_hint"] = _q()
    base["sale_end"] = _q()
    base["details"] = []
    base.update(facts)
    return {
        "intent": intent,
        "approval": approval or _approval(),
        "facts": base,
        "also_wording_or_image": False,
        "question": "",
        "lifestyle_requested": False,
    }


class FakeLLM:
    def __init__(self, out: dict[str, Any]) -> None:
        self.out = out
        self.requests: list[LLMRequest] = []

    def complete(self, req: LLMRequest) -> LLMResult:
        self.requests.append(req)
        parsed = ClassifiedReply.model_validate_json(json.dumps(self.out))
        return LLMResult(
            parsed=parsed, text=None, model="m", input_tokens=1, output_tokens=1, usd=Decimal(0)
        )


def _msg(text: str) -> ChannelMessage:
    return ChannelMessage(
        channel="email",
        message_id="r1",
        thread_id="jt",
        sender="owner@example.com",
        authenticated=True,
        received_at=datetime(2026, 11, 15, tzinfo=UTC),
        subject=None,
        text=text,
    )


def _run(text: str, out: dict[str, Any]) -> Any:
    llm = FakeLLM(out)
    res = classify_reply(_msg(text), llm=llm, job_context="ctx", job_id="T-1")
    return res, llm


def test_price_correction_with_quote() -> None:
    res, llm = _run("המחיר 480", _out(price=_q("480", "480")))
    assert res.intent == ReplyIntent.FACTS
    assert [(f.key, f.value, f.source, f.gmail_id) for f in res.facts] == [
        ("price", "480", "reply", "r1")
    ]
    req = llm.requests[0]
    assert (req.prompt, req.model_role, req.job_id) == ("classify_reply", "classify", "T-1")
    assert req.variables == {"reply_text": "המחיר 480", "job_context": "ctx"}


def test_value_without_exact_quote_is_dropped() -> None:
    res, _ = _run("המחיר ארבע מאות שמונים", _out(price=_q("480", "480")))
    assert res.facts == [] and res.unverified_fields == ["price"]
    assert res.intent == ReplyIntent.FACTS


def test_facts_intent_with_nothing_stated_becomes_unclear() -> None:
    res, _ = _run("תעשה מה שצריך", _out())
    assert res.intent == ReplyIntent.UNCLEAR


def test_other_intents_pass_through() -> None:
    for intent in ("status", "wording_or_image", "other", "unclear"):
        res, _ = _run("x", _out(intent))
        assert res.intent == intent


def test_details_from_an_answer_to_copied_questions() -> None:
    text = 'מהן מידות המברשת? - אורך 40 מ"מ\nלאילו משטחים? - מיועדת לכל סוגי המשטחים'
    res, _ = _run(
        text,
        _out(
            details=[
                _q('אורך 40 מ"מ', 'אורך 40 מ"מ'),
                _q("מיועדת לכל סוגי המשטחים", "מיועדת לכל סוגי המשטחים"),
            ]
        ),
    )
    assert res.intent == ReplyIntent.FACTS
    assert [(f.key, f.value, f.source) for f in res.facts] == [
        ("detail", 'אורך 40 מ"מ', "reply"),
        ("detail", "מיועדת לכל סוגי המשטחים", "reply"),
    ]


def test_a_lifestyle_request_alone_is_not_unclear() -> None:
    out = _out("facts")
    out["lifestyle_requested"] = True
    res, _ = _run("אפשר גם תמונת אווירה?", out)
    assert res.intent == ReplyIntent.FACTS and res.lifestyle_requested and res.facts == []


def test_sale_end_is_a_quoted_fact() -> None:
    res, _ = _run(
        "מבצע 399 עד 30.11",
        _out(sale_price=_q("399", "מבצע 399"), sale_end=_q("30.11", "עד 30.11")),
    )
    assert {f.key: f.value for f in res.facts} == {"sale_price": "399", "sale_end": "30.11"}
    assert not res.lifestyle_requested


# ---------------------------------------------------------------- approval in his own words
# (DEV 01.12.2026). The phrases are his, from the live thread of 01.12.2026.


def test_approval_in_his_words_with_seen_images() -> None:
    text = "מאשר תמונות 2 ו 3\nתמונה 1 לא להעלות\n\nמאשר"
    out = _out("approve", _approval("מאשר תמונות 2 ו 3", main_image=2, lifestyle="keep"))
    c = classify_reply(_msg(text), llm=FakeLLM(out), job_context="", job_id="j")  # type: ignore[arg-type]
    assert c.intent == ReplyIntent.APPROVE
    assert c.approval is not None
    assert (c.approval.version, c.approval.main_image, c.approval.lifestyle) == (None, 2, "keep")


def test_approval_of_a_named_version() -> None:
    out = _out("approve", _approval("מאשר", version=_q(2, "גרסה 2")))
    c = classify_reply(_msg("מאשר גרסה 2"), llm=FakeLLM(out), job_context="", job_id="j")  # type: ignore[arg-type]
    assert c.approval is not None and c.approval.version == 2


def test_approval_without_exact_words_is_unclear() -> None:
    out = _out("approve", _approval("מאשר הכל"))
    c = classify_reply(_msg("נראה טוב"), llm=FakeLLM(out), job_context="", job_id="j")  # type: ignore[arg-type]
    assert c.intent == ReplyIntent.UNCLEAR and c.approval is None


def test_a_version_number_the_reply_does_not_state_is_never_used() -> None:
    out = _out("approve", _approval("מאשר", version=_q(3, "מאשר")))
    c = classify_reply(_msg("מאשר"), llm=FakeLLM(out), job_context="", job_id="j")  # type: ignore[arg-type]
    assert c.intent == ReplyIntent.UNCLEAR
