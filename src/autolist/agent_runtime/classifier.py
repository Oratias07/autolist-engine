"""Classify an owner reply that is not an exact command (classify_reply v5, DEV 01.12.2026).

The model's output is not trusted:
- an approval in the owner's words (DEV 01.12.2026) counts only with an exact quote of the
  approving words, and a version number only with an exact quote that holds it. What it may
  approve is decided in code: a version he saw, or part of it (reply_step);
- there is no cancel intent here (cancel_resolver);
- every fact value must quote the reply text exactly, or it is dropped and asked about.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from autolist.core.facts import owner_details
from autolist.core.models import (
    ApprovalRequest,
    ChannelMessage,
    JobFact,
    ReplyClassification,
    ReplyIntent,
)
from autolist.llm.client import LLMClient, LLMRequest

MAX_OUTPUT_TOKENS = 1500


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Quoted[T](_M):
    value: T | None = Field(description="null when the reply does not state it explicitly")
    quote: str | None = Field(description="exact substring of the reply that states it")


class ReplyFacts(_M):
    name: Quoted[str]
    price: Quoted[Decimal]
    sale_price: Quoted[Decimal]
    quantity: Quoted[int]
    model: Quoted[str]
    barcode: Quoted[str]
    keywords: Quoted[list[str]]
    item_code: Quoted[str]
    category_hint: Quoted[str]
    sale_end: Quoted[str]
    details: list[Quoted[str]] = Field(description="other stated product facts, one per item")


class Approval(_M):
    quote: str = Field(description="the exact words of the reply that approve, or empty")
    version: Quoted[int]
    main_image: Literal[1, 2] | None = Field(description="the main image he keeps, or null")
    lifestyle: Literal["keep", "drop"] | None = Field(
        description="keep or drop the lifestyle image (image 3), or null when not said"
    )


class ClassifiedReply(_M):
    intent: Literal[
        "approve", "choose_images", "facts", "wording_or_image", "status", "other", "unclear"
    ]
    approval: Approval
    facts: ReplyFacts
    also_wording_or_image: bool
    lifestyle_requested: bool
    question: str = Field(description="one short question in Hebrew, or an empty string")


FIELDS = (
    "name",
    "price",
    "sale_price",
    "quantity",
    "model",
    "barcode",
    "keywords",
    "item_code",
    "category_hint",
    "sale_end",
)


def _text(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def classify_reply(
    message: ChannelMessage, *, llm: LLMClient, job_context: str, job_id: str
) -> ReplyClassification:
    result = llm.complete(
        LLMRequest(
            prompt="classify_reply",
            variables={"reply_text": message.text, "job_context": job_context},
            output_schema=ClassifiedReply,
            model_role="classify",
            job_id=job_id,
            max_output_tokens=MAX_OUTPUT_TOKENS,
        )
    )
    parsed = result.parsed
    if not isinstance(parsed, ClassifiedReply):
        raise TypeError("classify_reply returned no parsed result")
    facts: list[JobFact] = []
    unverified: list[str] = []
    for field in FIELDS:
        q: Quoted[object] = getattr(parsed.facts, field)
        if q.value is None or q.value == []:
            continue
        if not q.quote or q.quote not in message.text:
            unverified.append(field)
            continue
        facts.append(
            JobFact(
                key=field,
                value=_text(q.value),
                quote=q.quote,
                source="reply",
                gmail_id=message.message_id,
            )
        )
    facts += owner_details(parsed.facts.details, message, "reply")
    intent = ReplyIntent(parsed.intent)
    approval = None
    if intent == ReplyIntent.APPROVE:
        approval = _approval(parsed.approval, message.text)
        if approval is None:
            intent = ReplyIntent.UNCLEAR  # no exact approving words: never an approval
    elif intent == ReplyIntent.CHOOSE_IMAGES:
        a = parsed.approval
        if a.main_image is None and a.lifestyle is None:
            intent = ReplyIntent.UNCLEAR
        else:
            approval = ApprovalRequest(main_image=a.main_image, lifestyle=a.lifestyle)
    if (
        intent == ReplyIntent.FACTS
        and not facts
        and not unverified
        and not parsed.lifestyle_requested
    ):
        intent = ReplyIntent.UNCLEAR  # "facts" with nothing stated: never act on it
    return ReplyClassification(
        intent=intent,
        facts=facts,
        unverified_fields=unverified,
        also_wording_or_image=parsed.also_wording_or_image,
        question=parsed.question.strip(),
        lifestyle_requested=parsed.lifestyle_requested,
        approval=approval,
    )


def _approval(a: Approval, text: str) -> ApprovalRequest | None:
    """The approval as the code may trust it: the approving words are in the reply exactly,
    and a version number counts only when its quote is in the reply and holds that number."""
    if not a.quote.strip() or a.quote not in text:
        return None
    version = None
    if a.version.value is not None:
        q = a.version.quote or ""
        if not q or q not in text or str(a.version.value) not in q:
            return None  # a number the reply does not state: never guessed
        version = a.version.value
    return ApprovalRequest(version=version, main_image=a.main_image, lifestyle=a.lifestyle)
