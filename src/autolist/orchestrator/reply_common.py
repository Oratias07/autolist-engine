"""Shared by the reply steps: the job's status line, mails in the job's thread, the signature
check (security review 22.11.2026, L5) and the status reply."""

from __future__ import annotations

from autolist.core.models import (
    ChannelMessage,
    Job,
)
from autolist.orchestrator.intake_step import read
from autolist.orchestrator.runtime import (
    Runtime,
    original_subject,
    product_name,
    send,
    to_owner,
)


def status_line(rt: Runtime, job: Job) -> str:
    line = f"{job.job_id} \N{EN DASH} {product_name(job)}: {rt.states[job.state]}"
    if job.istores_product_id is not None:
        line += f", {rt.states['_product_id']} {job.istores_product_id}"
    return line


def job_mail(rt: Runtime, job: Job, msg: ChannelMessage, template: str, **extra: str) -> Job:
    _, saved = send(
        rt,
        to_owner(
            template,
            {"job_id": job.job_id, "product_name": product_name(job), **extra},
            to=rt.owner,
            thread_id=job.thread_id,
            in_reply_to=msg.rfc_message_id,
        ),
        job,
    )
    return saved or job


UNCLEAR_QUESTION = "_unclear_question"


def known_signature(rt: Runtime, job: Job, msg: ChannelMessage) -> bool:
    """No text after a "-- " line, or the same signature as in the owner's first email."""
    if not msg.signature:
        return True
    return read(rt, job.source_gmail_id).signature == msg.signature


def status_reply(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    send(
        rt,
        to_owner(
            "status_reply",
            {
                "original_subject": original_subject(msg.subject),
                "status_lines": status_line(rt, job),
            },
            to=rt.owner,
            thread_id=job.thread_id,
            in_reply_to=msg.rfc_message_id,
        ),
        job,
    )
    return {"job_id": job.job_id, "reply": "status"}
