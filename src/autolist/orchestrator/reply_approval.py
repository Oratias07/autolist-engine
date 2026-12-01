"""Approval of a version the owner saw, or of part of it (DEV 15.11.2026; in his own words since
01.12.2026). Nothing new is ever saved here: a change goes through a preview first."""

from __future__ import annotations

from typing import Literal

from autolist.channels.email.own_sent import sent_by_gmail_id, sent_by_rfc_id
from autolist.core.models import (
    ApprovedSelection,
    ChannelMessage,
    Job,
    JobState,
    JobVersion,
    ReplyClassification,
)
from autolist.core.state_machine import transition
from autolist.orchestrator.reply_common import job_mail, known_signature, status_reply
from autolist.orchestrator.runtime import (
    JOB_TASK_PATH,
    Runtime,
    numbered,
)
from autolist.orchestrator.sale_step import sale_blocked, sale_not_below, sale_questions


def not_seen_latest(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str] | None:
    """None when the reply answers an agent email of this thread that was sent at or after the
    latest preview (DEV 15.11.2026): he saw the latest. Else the answer already sent."""
    latest = job.versions[-1]
    email = rt.config.channels.email
    service = rt.gmail()
    answered = sent_by_rfc_id(service, msg.in_reply_to, config=email) if msg.in_reply_to else None
    if answered is None or answered.thread_id != msg.thread_id or latest.preview_gmail_id is None:
        job_mail(rt, job, msg, "approve_reply_to_preview", version=str(latest.number))
        return {"job_id": job.job_id, "reply": "not_a_preview_reply"}
    seen = None
    for version in reversed(job.versions):
        if version.preview_gmail_id is None:
            continue
        preview = sent_by_gmail_id(service, version.preview_gmail_id, config=email)
        if preview is not None and preview.sent_ms <= answered.sent_ms:
            seen = version
            break
    if seen is None:
        job_mail(rt, job, msg, "approve_reply_to_preview", version=str(latest.number))
        return {"job_id": job.job_id, "reply": "not_a_preview_reply"}
    if seen.number != latest.number:
        job_mail(
            rt,
            job,
            msg,
            "approve_old_version",
            old_version=str(seen.number),
            version=str(latest.number),
        )
        return {"job_id": job.job_id, "reply": "old_version"}
    return None


def approve(
    rt: Runtime,
    job: Job,
    msg: ChannelMessage,
    main_image: Literal[1, 2] | None = None,
    lifestyle: Literal["keep", "drop"] | None = None,
) -> dict[str, str]:
    """Approve the latest version, as shown or a part of it."""
    refused = not_seen_latest(rt, job, msg)
    if refused is not None:
        return refused
    return save(rt, job, msg, job.versions[-1], main_image=main_image, lifestyle=lifestyle)


def save(
    rt: Runtime,
    job: Job,
    msg: ChannelMessage,
    version: JobVersion,
    *,
    main_image: Literal[1, 2] | None,
    lifestyle: Literal["keep", "drop"] | None,
) -> dict[str, str]:
    """Save ``version`` as the owner saw it, or a part of it: which of its images. Nothing
    new is ever saved here: a change goes through a preview first (DEV 01.12.2026)."""
    shown = version.owner_choice or version.image_choice
    choice = main_image or shown
    if choice not in (version.image_options or [version.image_choice]):
        job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if lifestyle == "keep" and not version.lifestyle:
        question = rt.fragment(NO_LIFESTYLE_IN_VERSION, {"version": str(version.number)})
        job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    if version.number != job.versions[-1].number:
        if not version.facts:  # made before versions kept their facts: what he saw is unknown
            latest = str(job.versions[-1].number)
            job_mail(
                rt, job, msg, "approve_old_version", old_version=str(version.number), version=latest
            )
            return {"job_id": job.job_id, "reply": "old_version"}
        job = job.model_copy(update={"facts": version.facts})  # the price, quantity he saw
    selection = ApprovedSelection(
        version=version.number,
        image_choice=choice,
        lifestyle=version.lifestyle and lifestyle != "drop",
    )
    job = job.model_copy(update={"approved": selection})
    if sale_blocked(rt, job):  # a sale the version does not show is waiting for a fix
        if not sale_not_below(rt, job, msg.rfc_message_id):
            job_mail(rt, job, msg, "needs_info", questions_list=numbered(sale_questions(rt, job)))
        return {"job_id": job.job_id, "reply": "sale_pending"}
    job = transition(job, JobState.PUBLISHING, rt.now())
    rt.jobs.save(job)
    rt.queue.enqueue(JOB_TASK_PATH, {"event": "publish", "job_id": job.job_id})
    return {"job_id": job.job_id, "reply": "approved"}


NO_LIFESTYLE_IN_VERSION = "_no_lifestyle_in_version"
UNKNOWN_VERSION = "_unknown_version"
ALREADY_SHOWN = "_already_shown"


def approve_in_words(
    rt: Runtime, job: Job, msg: ChannelMessage, c: ReplyClassification
) -> dict[str, str] | None:
    """An approval in the owner's own words (DEV 01.12.2026). ``None``: the reply also asks
    for something new, which goes through a preview before anything is saved."""
    a = c.approval
    if a is None:
        return None
    if c.facts or c.unverified_fields or c.also_wording_or_image or c.lifestyle_requested:
        return None
    if job.state != JobState.AWAITING_APPROVAL:
        return status_reply(rt, job, msg)
    if not known_signature(rt, job, msg):  # text after a "-- " line (L5)
        job_mail(rt, job, msg, "approve_with_text", version=str(job.versions[-1].number))
        return {"job_id": job.job_id, "reply": "approve_with_text"}
    if a.version is None:  # the latest: he must have seen its preview
        return approve(rt, job, msg, a.main_image, a.lifestyle)
    version = job.version(a.version)
    if version is None or version.preview_gmail_id is None:
        question = rt.fragment(UNKNOWN_VERSION, {"version": str(a.version)})
        job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    return save(rt, job, msg, version, main_image=a.main_image, lifestyle=a.lifestyle)
