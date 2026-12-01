"""Step 3: the owner's reply in a job's own thread (decision DEV 15.11.2026).

Exact commands first, without a model: "מאשר", "בטל", "תמונה 1", "תמונה 2" (the words are in
the store repo). Approval binds to the latest preview: the reply's In-Reply-To must be that
email's Message-ID or any agent email sent after it in the thread (DEV 15.11.2026). "מאשר"
with other text never approves. Any other reply goes to
``classify_reply`` (no approve or cancel intent exists there): facts, a wording or image
request (the developer), a status question, something else (out of scope), or unclear (one
question, nothing changes).
"""

from __future__ import annotations

from typing import Literal

from autolist.agent_runtime.classifier import classify_reply
from autolist.agent_runtime.commands import parse_command
from autolist.channels.email.own_sent import sent_by_gmail_id, sent_by_rfc_id
from autolist.core.models import (
    ApprovedSelection,
    ChannelMessage,
    Job,
    JobState,
    JobVersion,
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
from autolist.orchestrator.intake_step import read
from autolist.orchestrator.new_version import limit_reached, new_version
from autolist.orchestrator.reply_facts import apply_facts, missing_required
from autolist.orchestrator.runtime import (
    JOB_TASK_PATH,
    Runtime,
    alert_developer,
    numbered,
    original_subject,
    product_name,
    send,
    to_owner,
)
from autolist.orchestrator.sale_step import sale_blocked, sale_not_below, sale_questions


def status_line(rt: Runtime, job: Job) -> str:
    line = f"{job.job_id} \N{EN DASH} {product_name(job)}: {rt.states[job.state]}"
    if job.istores_product_id is not None:
        line += f", {rt.states['_product_id']} {job.istores_product_id}"
    return line


def _job_mail(rt: Runtime, job: Job, msg: ChannelMessage, template: str, **extra: str) -> Job:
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


def _known_signature(rt: Runtime, job: Job, msg: ChannelMessage) -> bool:
    """No text after a "-- " line, or the same signature as in the owner's first email."""
    if not msg.signature:
        return True
    return read(rt, job.source_gmail_id).signature == msg.signature


def _status(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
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


def _not_seen_latest(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str] | None:
    """None when the reply answers an agent email of this thread that was sent at or after the
    latest preview (DEV 15.11.2026): he saw the latest. Else the answer already sent."""
    latest = job.versions[-1]
    email = rt.config.channels.email
    service = rt.gmail()
    answered = sent_by_rfc_id(service, msg.in_reply_to, config=email) if msg.in_reply_to else None
    if answered is None or answered.thread_id != msg.thread_id or latest.preview_gmail_id is None:
        _job_mail(rt, job, msg, "approve_reply_to_preview", version=str(latest.number))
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
        _job_mail(rt, job, msg, "approve_reply_to_preview", version=str(latest.number))
        return {"job_id": job.job_id, "reply": "not_a_preview_reply"}
    if seen.number != latest.number:
        _job_mail(
            rt,
            job,
            msg,
            "approve_old_version",
            old_version=str(seen.number),
            version=str(latest.number),
        )
        return {"job_id": job.job_id, "reply": "old_version"}
    return None


def _approve(
    rt: Runtime,
    job: Job,
    msg: ChannelMessage,
    main_image: Literal[1, 2] | None = None,
    lifestyle: Literal["keep", "drop"] | None = None,
) -> dict[str, str]:
    """Approve the latest version, as shown or a part of it."""
    refused = _not_seen_latest(rt, job, msg)
    if refused is not None:
        return refused
    return _save(rt, job, msg, job.versions[-1], main_image=main_image, lifestyle=lifestyle)


def _save(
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
        _job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if lifestyle == "keep" and not version.lifestyle:
        question = rt.fragment(NO_LIFESTYLE_IN_VERSION, {"version": str(version.number)})
        _job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    if version.number != job.versions[-1].number:
        if not version.facts:  # made before versions kept their facts: what he saw is unknown
            latest = str(job.versions[-1].number)
            _job_mail(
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
            _job_mail(rt, job, msg, "needs_info", questions_list=numbered(sale_questions(rt, job)))
        return {"job_id": job.job_id, "reply": "sale_pending"}
    job = transition(job, JobState.PUBLISHING, rt.now())
    rt.jobs.save(job)
    rt.queue.enqueue(JOB_TASK_PATH, {"event": "publish", "job_id": job.job_id})
    return {"job_id": job.job_id, "reply": "approved"}


NO_LIFESTYLE_IN_VERSION = "_no_lifestyle_in_version"
UNKNOWN_VERSION = "_unknown_version"
ALREADY_SHOWN = "_already_shown"


def _approve_in_words(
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
        return _status(rt, job, msg)
    if not _known_signature(rt, job, msg):  # text after a "-- " line (L5)
        _job_mail(rt, job, msg, "approve_with_text", version=str(job.versions[-1].number))
        return {"job_id": job.job_id, "reply": "approve_with_text"}
    if a.version is None:  # the latest: he must have seen its preview
        return _approve(rt, job, msg, a.main_image, a.lifestyle)
    version = job.version(a.version)
    if version is None or version.preview_gmail_id is None:
        question = rt.fragment(UNKNOWN_VERSION, {"version": str(a.version)})
        _job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    return _save(rt, job, msg, version, main_image=a.main_image, lifestyle=a.lifestyle)


def _lifestyle_add(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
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


def _lifestyle_remove(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
    job = job.model_copy(update={"lifestyle_requested": False})
    rt.jobs.save(job)
    if job.state != JobState.AWAITING_APPROVAL or not job.versions[-1].lifestyle:
        return _status(rt, job, msg)
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice, drop_lifestyle=True)
    return {"job_id": job.job_id, "reply": "lifestyle_removed"}


async def _no_sale(rt: Runtime, job: Job, msg: ChannelMessage) -> dict[str, str]:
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
        return _status(rt, job, msg)
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=job.versions[-1].owner_choice)
    return {"job_id": job.job_id, "reply": "no_sale"}


def _choose_image(
    rt: Runtime, job: Job, msg: ChannelMessage, choice: Literal[1, 2]
) -> dict[str, str]:
    latest = job.versions[-1]
    if choice == 2 and 2 not in latest.image_options:
        _job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=choice)
    return {"job_id": job.job_id, "reply": f"image_{choice}"}


def _choose_images(
    rt: Runtime,
    job: Job,
    msg: ChannelMessage,
    main_image: Literal[1, 2] | None,
    lifestyle: Literal["keep", "drop"] | None,
) -> dict[str, str]:
    """A choice among the images he saw, in his words ("להעלות רק את 2 ואת 3", live
    01.12.2026): a new version with that choice, to approve. Nothing new is made."""
    if job.state != JobState.AWAITING_APPROVAL:
        return _status(rt, job, msg)
    latest = job.versions[-1]
    if main_image == 2 and 2 not in latest.image_options:
        _job_mail(rt, job, msg, "image_2_unavailable")
        return {"job_id": job.job_id, "reply": "no_image_2"}
    if lifestyle == "keep" and not latest.lifestyle:
        question = rt.fragment(NO_LIFESTYLE_IN_VERSION, {"version": str(latest.number)})
        _job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "unclear"}
    choice = main_image or latest.owner_choice
    drop = lifestyle == "drop" and latest.lifestyle
    if choice in (None, latest.owner_choice or latest.image_choice) and not drop:
        # the latest preview already shows it: say so, and how to save it
        question = rt.fragment(ALREADY_SHOWN, {"version": str(latest.number)})
        _job_mail(rt, job, msg, "reply_unclear", question=question)
        return {"job_id": job.job_id, "reply": "already_shown"}
    if limit_reached(rt, job, msg):
        return {"job_id": job.job_id, "reply": "revision_limit"}
    new_version(rt, job, msg, owner_choice=choice, drop_lifestyle=drop)
    return {"job_id": job.job_id, "reply": "images_chosen"}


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
        return _status(rt, job, msg)
    waiting = job.state == JobState.AWAITING_APPROVAL
    if command == "approve":
        if not waiting:
            return _status(rt, job, msg)
        if not _known_signature(rt, job, msg):
            # "מאשר", then "-- " and more text: something was written after the word
            # (security review 22.11.2026, L5). Never a clean approval.
            _job_mail(rt, job, msg, "approve_with_text", version=str(job.versions[-1].number))
            return {"job_id": job.job_id, "reply": "approve_with_text"}
        return _approve(rt, job, msg)
    if command == "cancel":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return _status(rt, job, msg)
        job = transition(job, JobState.CANCELLED, rt.now(), error="cancelled by the owner")
        rt.jobs.save(job)
        _job_mail(rt, job, msg, "cancelled")
        return {"job_id": job.job_id, "reply": "cancelled"}
    if command in ("image_1", "image_2"):
        if not waiting:
            return _status(rt, job, msg)
        return _choose_image(rt, job, msg, 1 if command == "image_1" else 2)
    if command == "lifestyle_add":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return _status(rt, job, msg)
        return _lifestyle_add(rt, job, msg)
    if command == "lifestyle_remove":
        return _lifestyle_remove(rt, job, msg)
    if command == "no_sale":
        if job.state not in (JobState.NEEDS_INFO, JobState.AWAITING_APPROVAL):
            return _status(rt, job, msg)
        return await _no_sale(rt, job, msg)
    c = classify_reply(msg, llm=rt.llm, job_context=_context(rt, job), job_id=job.job_id)
    if c.intent == ReplyIntent.APPROVE:
        done = _approve_in_words(rt, job, msg, c)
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
            return _status(rt, job, msg)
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
        return _choose_images(rt, job, msg, c.approval.main_image, c.approval.lifestyle)
    if c.intent == ReplyIntent.STATUS:
        return _status(rt, job, msg)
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
        _job_mail(rt, job, msg, "change_not_supported")
        return {"job_id": job.job_id, "reply": "change_not_supported"}
    if c.intent == ReplyIntent.FACTS and job.state in (
        JobState.NEEDS_INFO,
        JobState.AWAITING_APPROVAL,
    ):
        if c.also_wording_or_image:
            alert_developer(rt, job.job_id, "change_request", job.state, msg.text[:1000])
        return await apply_facts(rt, job, msg, c)
    if c.intent == ReplyIntent.FACTS:
        return _status(rt, job, msg)  # working on it now (RECEIVED, GENERATING, PUBLISHING)
    if job.state == JobState.NEEDS_INFO and not missing_required(rt, job):
        # every required detail is there: the open question was the model's own (for
        # example the photo check), and this reply answers it. Go on; the preview shows the
        # photo, and the owner can still cancel (P1-08: no loop on a plain "כן").
        answered = c.model_copy(update={"facts": [], "unverified_fields": [], "question": ""})
        return await apply_facts(rt, job, msg, answered)
    # always a question (DEV 22.11.2026): the model's own, else the store's fallback
    question = c.question or rt.fragment(UNCLEAR_QUESTION, {})
    _job_mail(rt, job, msg, "reply_unclear", question=question)
    return {"job_id": job.job_id, "reply": "unclear"}
