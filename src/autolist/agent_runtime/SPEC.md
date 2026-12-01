---
module: agent_runtime
status: approved         # fast-track exact commands only (below), decision DEV 15.11.2026. The rest stays TBD for phase 3.
phase: 1 (fast track) / 3
---

## Fast track (phase 1) — exact reply commands (approved, DEV 15.11.2026)
File: `commands.py`. Pure.
- `parse_command(text, words) -> "approve" | "cancel" | "image_1" | "image_2" | None`: the reply (already cut of quote and signature by `channels`) is a command only when its whole text equals a command word from the store repo (`agent/commands.yaml`, loaded by `core.playbook.load_commands`). Normalizing removes direction marks, extra whitespace and one trailing period, nothing else.
- `mentions(text, word)`: kept for cancel resolution. Since 01.12.2026 "מאשר" with other text goes to the classifier (below).
- No model is involved in the exact commands.
- Tests: `tests/agent_runtime/test_commands.py` ("לא מאשר", "מאשר אבל…", "מאשר!", a phone signature line: none is a command).

## Fast track — reply classifier (approved, DEV 15.11.2026: classify_reply v1, model Haiku)
File: `classifier.py`. `classify_reply(message, *, llm, job_context, job_id) -> ReplyClassification` (core).
- One call on the `classify` model, strict JSON, no tools. The reply is untrusted; `job_context` is built by the orchestrator from trusted data only (state, version number, the names of known fields, no owner text).
- Intents: `approve`, `choose_images`, `facts`, `wording_or_image`, `status`, `other`, `unclear`. There is no cancel intent.
- **Approval in the owner's words (classify_reply v5, DEV 01.12.2026).**
  - The model proposes; the code decides.
  - `approve` counts only when `approval.quote` (the approving words) is an exact substring of the reply. A version number counts only when its quote is in the reply and holds that number. Otherwise the intent is `unclear`.
  - `approval.main_image` (1 or 2) and `approval.lifestyle` (keep or drop) name parts of a version he saw.
  - What may be saved is decided in `orchestrator.reply_step`: a version he saw, or part of it; anything new goes through a preview first.
  - `choose_images` is the same choice, without an approval.
  - The phrases of the live thread (01.12.2026) are test cases, and each new real phrase of the owner is added as one (DEV: "נלמד את השפה שלו").
- Every fact must quote the reply exactly, or it is dropped and listed in `unverified_fields`. `facts` with nothing stated becomes `unclear`.
- Live eval before first use: engine `scripts/spike/classify_eval.py` on store `fixtures/samples/p1-07-classify.yaml` (store `live` workflow, task `p1-07-classify-eval`, paid, no store writes).

# agent_runtime

## Purpose
Maps a classified owner message to exactly one tool from the closed set in `$AUTOLIST_STORE_DIR/agent/tools/`. It enforces guardrails (version-bound approval, out-of-scope refusal, max 3 revision rounds) and keeps per-thread memory in Firestore. It never executes store writes itself: it returns a tool call for the orchestrator.

## Planned files
dispatcher.py, guardrails.py, thread_memory.py

## Inputs
TBD in this SPEC before code.

## Outputs
TBD.

## Side effects
TBD. Default: none (pure).

## Errors
TBD.

## Allowed dependencies
`autolist.core`, `autolist.llm`.

## Not responsible for
TBD.

## Acceptance criteria
Taken from the phase file in the store repo, then refined here.
