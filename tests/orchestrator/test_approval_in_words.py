"""Approval in the owner's own words (DEV 01.12.2026). He always sees the final product:
a version he saw, or part of it, is saved at once; anything new is a preview first.

The phrases are his, from the live thread of 01.12.2026 (a set of 6 highlighters, printed text
on the box, so image 1 was shown as the main image).
"""

from __future__ import annotations

from typing import Any

from autolist.core.models import JobState
from autolist.orchestrator.job_runner import run_task
from tests.orchestrator.rig import (
    EMAIL_TEXT,
    Rig,
    approval,
    classified,
    email,
    extraction,
    item,
    q,
)

S = JobState
TEXT = EMAIL_TEXT  # the rig's product; the phrases below are his


def _job(rig: Rig) -> Any:
    return rig.jobs.get("T-1")


def _last_sent(rig: Rig) -> str:
    return f"<s{len(rig.mail.sent)}@example.com>"


async def _reply(rig: Rig, text: str, out: dict[str, Any] | None = None) -> Any:
    if out is not None:
        rig.llm.classify = out
    gid = f"r{len(rig.messages)}"
    rig.messages[gid] = email(text, thread=_job(rig).thread_id, in_reply_to=_last_sent(rig))
    return await run_task(rig.rt, {"event": "email_received", "gmail_id": gid})


async def _with_lifestyle() -> Rig:
    """As in the live thread: the shown version has image 1 as the main image, image 2
    attached, and a lifestyle image (version 3 here: "תמונה 1", then "תמונת אווירה")."""
    rig = Rig(extraction([item()]))
    rig.messages["g1"] = email(TEXT)
    await run_task(rig.rt, {"event": "email_received", "gmail_id": "g1"})
    await run_task(rig.rt, {"event": "generate", "job_id": "T-1"})
    assert (await _reply(rig, "תמונה 1"))["reply"] == "image_1"
    assert (await _reply(rig, "תמונת אווירה"))["reply"] == "lifestyle_added"
    v3 = _job(rig).versions[-1]
    assert (v3.number, v3.image_choice, v3.image_options, v3.lifestyle) == (3, 1, [1, 2], True)
    return rig


async def _publish(rig: Rig) -> dict[str, Any]:
    await run_task(rig.rt, {"event": "publish", "job_id": "T-1"})
    assert _job(rig).state == S.SAVED_HIDDEN
    assert rig.posted is not None
    return rig.posted


def _saved_image(rig: Rig, n: int) -> bytes:
    """The bytes of image ``n`` as attached to the version 2 preview."""
    preview = next(m for m in reversed(rig.mail.sent) if m.template == "ready_for_approval")
    names = {1: "image-1.jpg", 2: "image-2.jpg", 3: "image-3.jpg"}
    return next(a.data for a in preview.attachments if a.filename == names[n])


async def test_his_words_approve_images_2_and_3_and_save_at_once() -> None:
    """16:10: "מאשר תמונות 2 ו 3 / תמונה 1 לא להעלות / מאשר" was refused. Now it saves what
    he saw: image 2 as the main image, the lifestyle image as an extra."""
    rig = await _with_lifestyle()
    text = "מאשר תמונות 2 ו 3\nתמונה 1 לא להעלות\n\nמאשר"
    out = await _reply(
        rig,
        text,
        classified(
            "approve",
            approve=approval("מאשר תמונות 2 ו 3", main_image=2, lifestyle="keep"),
        ),
    )
    assert out["reply"] == "approved"
    job = _job(rig)
    assert job.approved is not None
    assert (job.approved.version, job.approved.image_choice, job.approved.lifestyle) == (
        3,
        2,
        True,
    )
    assert len(job.versions) == 3  # nothing new was made
    posted = await _publish(rig)
    assert len(posted["images"]) == 1  # the lifestyle image, as an extra
    receipt = rig.mail.sent[-1]
    assert receipt.template == "saved_hidden"
    assert receipt.variables["version"] == "3"
    assert receipt.variables["images_saved"] == "<_saved_images_with_lifestyle main_image=2>"


async def test_his_words_choose_images_2_and_3_without_approving() -> None:
    """16:13: "להעלות תמונות 2 ו 3 בלבד" got "not supported". It is a choice of seen images.
    Image 1 is the main image: a version with image 2, to approve."""
    rig = await _with_lifestyle()
    out = await _reply(
        rig,
        "להעלות תמונות 2 ו 3 בלבד",
        classified("choose_images", approve=approval(main_image=2, lifestyle="keep")),
    )
    assert out["reply"] == "images_chosen"
    v4 = _job(rig).versions[-1]
    assert (v4.number, v4.image_choice, v4.lifestyle) == (4, 2, True)
    assert len(rig.images.requests) == 2  # main and lifestyle once each: nothing made again
    assert _job(rig).state == S.AWAITING_APPROVAL


async def test_choosing_what_is_already_shown_says_how_to_save() -> None:
    rig = await _with_lifestyle()
    out = await _reply(
        rig,
        "להעלות תמונות 1 ו 3",
        classified("choose_images", approve=approval(main_image=1, lifestyle="keep")),
    )
    assert out["reply"] == "already_shown"
    assert rig.mail.sent[-1].variables["question"] == "<_already_shown version=3>"


async def test_his_words_approve_all() -> None:
    """16:15: "מאשר הכל" was refused."""
    rig = await _with_lifestyle()
    out = await _reply(rig, "מאשר הכל", classified("approve", approve=approval("מאשר הכל")))
    assert out["reply"] == "approved"
    sel = _job(rig).approved
    assert (sel.version, sel.image_choice, sel.lifestyle) == (3, 1, True)  # as shown


async def test_approve_without_the_lifestyle_image() -> None:
    rig = await _with_lifestyle()
    out = await _reply(
        rig,
        "מאשר, בלי תמונת אווירה",
        classified("approve", approve=approval("מאשר", lifestyle="drop")),
    )
    assert out["reply"] == "approved"
    assert _job(rig).approved.lifestyle is False
    posted = await _publish(rig)
    assert not posted.get("images")  # no extra image


async def test_approve_a_named_older_version_saves_what_it_showed() -> None:
    """ "מאשר גרסה 1" after a price change in version 2: version 1's price is saved."""
    rig = await _with_lifestyle()
    out = await _reply(rig, "המחיר 30", classified("facts", price=q("30", "30")))
    assert out["reply"] == "new_version"
    assert _job(rig).fact("price").value == "30"
    out = await _reply(
        rig,
        "מאשר גרסה 1",
        classified("approve", approve=approval("מאשר", version=q(1, "גרסה 1"))),
    )
    assert out["reply"] == "approved"
    job = _job(rig)
    assert job.approved.version == 1 and job.approved.lifestyle is False  # v1 had none
    assert job.approved.image_choice == 2  # what version 1 showed
    assert job.fact("price").value != "30"  # the price version 1 showed


async def test_an_unknown_version_is_a_question() -> None:
    rig = await _with_lifestyle()
    out = await _reply(
        rig,
        "מאשר גרסה 7",
        classified("approve", approve=approval("מאשר", version=q(7, "גרסה 7"))),
    )
    assert out["reply"] == "unclear"
    assert rig.mail.sent[-1].variables["question"] == "<_unknown_version version=7>"
    assert _job(rig).state == S.AWAITING_APPROVAL


async def test_keeping_a_lifestyle_image_that_was_never_shown_is_a_question() -> None:
    rig = Rig(extraction([item()]))
    rig.messages["g1"] = email(TEXT)
    await run_task(rig.rt, {"event": "email_received", "gmail_id": "g1"})
    await run_task(rig.rt, {"event": "generate", "job_id": "T-1"})
    out = await _reply(
        rig,
        "מאשר עם תמונת אווירה",
        classified("approve", approve=approval("מאשר", lifestyle="keep")),
    )
    assert out["reply"] == "unclear"
    assert _job(rig).state == S.AWAITING_APPROVAL


async def test_approval_in_words_still_needs_the_latest_preview_seen() -> None:
    """He answered version 1's email after version 2 was sent: which one he saw is asked."""
    rig = await _with_lifestyle()
    gid = f"r{len(rig.messages)}"
    rig.llm.classify = classified("approve", approve=approval("מאשר הכל"))
    rig.messages[gid] = email(
        "מאשר הכל", thread=_job(rig).thread_id, in_reply_to="<s2@example.com>"
    )
    out = await run_task(rig.rt, {"event": "email_received", "gmail_id": gid})
    assert out["reply"] == "old_version"
    assert _job(rig).state == S.AWAITING_APPROVAL
