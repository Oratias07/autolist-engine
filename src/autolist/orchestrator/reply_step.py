"""Step 3: the owner's reply in a job's own thread (decision DEV 15.11.2026).

Exact commands first, without a model: "מאשר", "בטל", "תמונה 1", "תמונה 2" (the words are in
the store repo). Approval binds to the latest preview: the reply's In-Reply-To must be that
email's Message-ID or any agent email sent after it in the thread (DEV 15.11.2026). "מאשר"
with other text goes to ``classify_reply`` (v5): an approval in his words (``reply_approval``),
a choice of seen images (``reply_images``), facts, a wording or image request (the developer),
a status question, something else (out of scope), or unclear (one question, nothing changes).
This module only routes; the steps live in ``reply_approval``, ``reply_images`` and
``reply_facts``.
"""

from __future__ import annotations

from autolist.agent_runtime.classifier import classify_reply
from autolist.agent_runtime.commands import parse_command
from autolist.core.models import (
    ChannelMessage,
    Job,
    JobState,
    ReplyClassification,
    ReplyIntent,
)
from autolist.core.sale import without_sale
from autolist.core.state_machine import FINAL, transition
from autolist.orchestrator.cancel_step import cancel_by_text
from autolist.orchestrator.generate_step import (
    job_photos,
    lifestyle_failed,
    lifestyle_image,
)
from autolist.orchestrator.new_version import limit_reached, new_version
from autolist.orchestrator.reply_approval import approve, approve_in_words
from autolist.orchestrator.reply_common import (
    UNCLEAR_QUESTION,
    job_mail,
    known_signature,
    status_reply,
)
from autolist.orchestrator.reply_facts import apply_facts, missing_required
from autolist.orchestrator.reply_images import (
    choose_image,
    choose_images,
    lifestyle_add,
    lifestyle_remove,
)
from autolist.orchestrator.runtime import (
    Runtime,
    alert_developer,
    original_subject,
    send,
    to_owner,
)


async def no_sale(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    """ "בלי מבצע": every sale fact is removed, then the job goes on as after any answer."""
    had_sale = job.fact("sale_price") is not None
    job = without_sale(job)
    rt.jobs.save(job)
    nothing = ReplyClassification(
        intent=ReplyIntent.FACTS,
        facts=[],
        unverified_fields=[],
        also_wording_or_image=False,
        question="",
    )
    if job.state == JobState.NEEDS_INFO:
        return await apply_facts(rt, job, msg, nothing)
    if job.state != JobState.AWAITING_APPROVAL or not had_sale:
        return status_reply(rt, job, msg)
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice)
    return {"job_id": job.job_id, "reply": "no_sale"}


def _context(rt: Runtime, job: Job) -> str:
    """Trusted context only: no owner text, so a product name cannot carry an instruction."""
    known = ", ".join(sorted({f.key for f in job.facts})) or "-"
    version = str(job.versions[-1].number) if job.versions else "-"
    return f"state: {job.state}\nlatest preview version: {version}\nknown details: {known}"


async def handle_reply(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    if msg.rfc_message_id:  # the newest message of the thread: every answer follows it
        job = job.model_copy(update={"last_rfc_message_id": msg.rfc_message_id})
        rt.jobs.save(job)
    command = parse_command(msg.text, rt.commands)
    if command is None:  # "בטל את שני המוצרים": any job of the same owner email
        siblings = rt.jobs.by_source_thread(job.source_thread_id) or [job]
        done = cancel_by_text(rt, siblings, msg, here=job)
        if done is not None:
            return done
    if job.state in FINAL:
        return status_reply(rt, job, msg)
    waiting = job.state == JobState.AWAITING_APPROVAL
    if command == "approve":
        if not waiting:
            return status_reply(rt, job, msg)
        if not known_signature(rt, job, msg):
            # "מאשר", then "-- " and more text: something was written after the word
            # (security review 22.11.2026, L5). Never a clean approval.
            job_mail(rt, job, msg, "approve_with_text", version=str(job.versions[-1].number))
            return {"job_id": job.job_id, "reply": "approve_with_text"}
        return approve(rt, job, msg)
    if command == "cancel":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return status_reply(rt, job, msg)
        job = transition(job, JobState.CANCELLED, rt.now(), error="cancelled by the owner")
        rt.jobs.save(job)
        job_mail(rt, job, msg, "cancelled")
        return {"job_id": job.job_id, "reply": "cancelled"}
    if command in ("image_1", "image_2"):
        if not waiting:
            return status_reply(rt, job, msg)
        return choose_image(rt, job, msg, 1 if command == "image_1" else 2)
    if command == "lifestyle_add":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return status_reply(rt, job, msg)
        return lifestyle_add(rt, job, msg)
    if command == "lifestyle_remove":
        return lifestyle_remove(rt, job, msg)
    if command == "no_sale":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return status_reply(rt, job, msg)
        return await no_sale(rt, job, msg)
    c = classify_reply(msg, llm=rt.llm, job_context=_context(rt, job), job_id=job.job_id)
    if c.intent == ReplyIntent.APPROVE:
        done = approve_in_words(rt, job, msg, c)
        if done is not None:
            return done
        # an approval together with something new: the change first, as a new version with a
        # preview; he approves that one (DEV 01.12.2026: he always sees the final product)
        changed = c.facts or c.unverified_fields or c.lifestyle_requested
        intent = ReplyIntent.FACTS if changed else ReplyIntent.WORDING_OR_IMAGE
        c = c.model_copy(update={"intent": intent, "approval": None})
    if c.lifestyle_requested and c.intent in (ReplyIntent.FACTS, ReplyIntent.WORDING_OR_IMAGE):
        if c.also_wording_or_image:
            alert_developer(rt, job.job_id, "change_request", job.state, msg.text[:1000])
        if job.state == JobState.NEEDS_INFO:
            job = job.model_copy(update={"lifestyle_requested": True})
            rt.jobs.save(job)
            return await apply_facts(rt, job, msg, c)
        if not waiting:
            return status_reply(rt, job, msg)
        if limit_reached(rt, job, msg):
            return {"job_id": job.job_id, "reply": "revision_limit"}
        job = job.model_copy(update={"lifestyle_requested": True})
        rt.jobs.save(job)
        image = lifestyle_image(rt, job, job_photos(rt, job))
        if image is None:
            lifestyle_failed(rt, job, msg.rfc_message_id)
            if not c.facts:
                return {"job_id": job.job_id, "reply": "lifestyle_failed"}
        if not c.facts:
            new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice, lifestyle=image)
            return {"job_id": job.job_id, "reply": "lifestyle_added"}
        return await apply_facts(rt, job, msg, c, lifestyle=image)
    if c.intent == ReplyIntent.CHOOSE_IMAGES and c.approval is not None:
        return choose_images(rt, job, msg, c.approval.main_image, c.approval.lifestyle)
    if c.intent == ReplyIntent.STATUS:
        return status_reply(rt, job, msg)
    if c.intent == ReplyIntent.OTHER:
        send(
            rt,
            to_owner(
                "out_of_scope",
                {"original_subject": original_subject(msg.subject)},
                to=rt.owner,
                thread_id=job.thread_id,
                in_reply_to=msg.rfc_message_id,
            ),
            job,
        )
        return {"job_id": job.job_id, "reply": "out_of_scope"}
    if c.intent == ReplyIntent.WORDING_OR_IMAGE:
        alert_developer(rt, job.job_id, "change_request", job.state, msg.text[:1000])
        job_mail(rt, job, msg, "change_not_supported")
        return {"job_id": job.job_id, "reply": "change_not_supported"}
    if c.intent == ReplyIntent.FACTS and job.state in (
        JobState.NEEDS_INFO,
        JobState.AWAITING_APPROVAL,
    ):
        if c.also_wording_or_image:
            alert_developer(rt, job.job_id, "change_request", job.state, msg.text[:1000])
        return await apply_facts(rt, job, msg, c)
    if c.intent == ReplyIntent.FACTS:
        return status_reply(rt, job, msg)  # working on it now (RECEIVED, GENERATING, PUBLISHING)
    if job.state == JobState.NEEDS_INFO and not missing_required(rt, job):
        # every required detail is there: the open question was the model's own (for
        # example the photo check), and this reply answers it. Go on; the preview shows the
        # photo, and the owner can still cancel (P1-08: no loop on a plain "כן").
        answered = c.model_copy(update={"facts": [], "unverified_fields": [], "question": ""})
        return await apply_facts(rt, job, msg, answered)
    # always a question (DEV 22.11.2026): the model's own, else the store's fallback
    question = c.question or rt.fragment(UNCLEAR_QUESTION, {})
    job_mail(rt, job, msg, "reply_unclear", question=question)
    return {"job_id": job.job_id, "reply": "unclear"}
