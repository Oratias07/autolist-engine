"""Image choices in a reply: image 1 or 2, the lifestyle image added or removed, or a choice of
seen images in his words ("להעלות רק את 2 ואת 3", live 01.12.2026). A new version, to approve."""

from __future__ import annotations

from typing import Literal

from autolist.core.models import (
    ChannelMessage,
    Job,
    JobState,
)
from autolist.orchestrator.generate_step import (
    job_photos,
    lifestyle_failed,
    lifestyle_image,
)
from autolist.orchestrator.new_version import limit_reached, new_version
from autolist.orchestrator.reply_approval import ALREADY_SHOWN, NO_LIFESTYLE_IN_VERSION
from autolist.orchestrator.reply_common import job_mail, status_reply
from autolist.orchestrator.runtime import (
    Runtime,
)


def lifestyle_add(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    """ "תמונת אווירה": waiting for info, it is noted for the preview; waiting for approval, a
    lifestyle image is made now (a new one, also when one is attached) and sent in a version."""
    if job.state == JobState.NEEDS_INFO:
        rt.jobs.save(job.model_copy(update={"lifestyle_requested": True}))
        return {"job_id": job.job_id, "reply": "lifestyle_noted"}
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    fresh = job.versions[-1].lifestyle  # asked again while one is attached: a new one
    job = job.model_copy(update={"lifestyle_requested": True})
    rt.jobs.save(job)
    image = lifestyle_image(rt, job, job_photos(rt, job), fresh=fresh)
    if image is None:
        lifestyle_failed(rt, job, msg.rfc_message_id)
        return {"job_id": job.job_id, "reply": "lifestyle_failed"}
    new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice, lifestyle=image)
    return {"job_id": job.job_id, "reply": "lifestyle_added"}


def lifestyle_remove(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    job = job.model_copy(update={"lifestyle_requested": False})
    rt.jobs.save(job)
    if job.state != JobState.AWAITING_APPROVAL or not job.versions[-1].lifestyle:
        return status_reply(rt, job, msg)
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice, drop_lifestyle=True)
    return {"job_id": job.job_id, "reply": "lifestyle_removed"}


def choose_image(
    rt: Runtime, job: Job, msg: ChannelMessage, choice: Literal[1, 2]
) -> dict[str, str]:
    latest = job.versions[-1]
    if choice == 2 and 2 not in latest.image_options:
        job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=choice)
    return {"job_id": job.job_id, "reply": f"image_{choice}"}


def choose_images(
    rt: Runtime,
    job: Job,
    msg: ChannelMessage,
    main_image: Literal[1, 2] | None,
    lifestyle: Literal["keep", "drop"] | None,
) -> dict[str, str]:
    """A choice among the images he saw, in his words ("להעלות רק את 2 ואת 3", live
    01.12.2026): a new version with that choice, to approve. Nothing new is made."""
    if job.state != JobState.AWAITING_APPROVAL:
        return status_reply(rt, job, msg)
    latest = job.versions[-1]
    if main_image == 2 and 2 not in latest.image_options:
        job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if lifestyle == "keep" and not latest.lifestyle:
        question = rt.fragment(NO_LIFESTYLE_IN_VERSION, {"version": str(latest.number)})
        job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    choice = main_image or latest.owner_choice
    drop = lifestyle == "drop" and latest.lifestyle
    if choice in (None, latest.owner_choice or latest.image_choice) and not drop:
        # the latest preview already shows it: say so, and how to save it
        question = rt.fragment(ALREADY_SHOWN, {"version": str(latest.number)})
        job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "already_shown"}
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=choice, drop_lifestyle=drop)
    return {"job_id": job.job_id, "reply": "images_chosen"}
