---
module: orchestrator
status: approved         # P0-09 skeleton only (cost-alert delivery); the rest is written and approved at the start of phase 1
approved_by: DEV (Or)
approved_at: 2026-11-02  # PR #19 + chat, including the 4 decisions listed there
phase: 0 (P0-09 skeleton), 1 (everything else)
---

# orchestrator

## Purpose
The only package allowed to import feature modules. It wires them together: it receives channel events, drives the job state machine (core), calls feature modules in order, and hands results to channels and publish. It contains no business logic: no prompt text, no product rules, no field decisions, no cost arithmetic. Cloud Run entrypoints (Pub/Sub push, Cloud Tasks handlers, Scheduler jobs) live here.

**P0-09 scope (this proposal):** one file, `cost_alerts.py`. It drains the cost ledger's alert outbox and sends the owner one email per drain. Everything else in this SPEC stays TBD until phase 1.

## Planned files
- `cost_alerts.py` (P0-09)
- `orchestrator.py`, `entrypoints.py`, `tasks_queue.py` (phase 1)

## Inputs (P0-09)
`deliver_cost_alerts(ledger, channel, owner, open_jobs, now) -> list[str]`
- `ledger`: `core.cost_ledger.CostLedger`.
- `channel`: anything with `send(OutboundMessage) -> str` (a local `Sender` protocol; every `channels.base.Channel` satisfies it, and so does the send-only `GmailSender`).
- `owner`: the owner's address, from `store.yaml` (the allowlisted sender). Never a literal.
- `open_jobs`: an `OpenJobsCounter` protocol (`count() -> int`). Phase 0 has no job runner. Its implementation is `NoJobsYet`, which returns 0 because no job can exist yet. In phase 1 it is replaced by the job store.
- `now`: aware datetime (injectable for tests).

## Outputs
The message ids returned by the channel, in send order. An empty list when the outbox was empty.

## Behaviour (P0-09)
1. `events = ledger.drain_alerts()`. If empty, return `[]`.
2. If any event is `CostCapReached`, send **one** `budget_cap_reached` and nothing else for this drain. The cap email already says paid work stopped.
3. Otherwise, send **one** `cost_alert` for the highest threshold in the drain. A single spend that crosses 30 and 40 at once sends one email, not two.
4. Template variables come only from `ledger.month_summary(now)` (core) and `open_jobs.count()`. This module only formats them as strings: USD with 2 decimals, dates `DD.MM.YYYY`.

| template | variable | source |
| --- | --- | --- |
| `cost_alert` | `month_spend`, `monthly_cap` | summary |
| | `llm_spend`, `image_spend`, `search_spend` | summary, by `CostEntry.category` |
| | `jobs_count` | summary: distinct non-null `job_id` this month |
| | `next_threshold` | summary: the next threshold above spend; when none is left, `monthly_cap` (the next email is the cap email) |
| `budget_cap_reached` | `monthly_cap` | summary |
| | `reset_date` | summary: first day of next month, in `store.timezone` |
| | `open_jobs_count` | `open_jobs.count()` |

## Side effects
Only through `channel.send`. Draining the outbox is the ledger's own state change.

## Errors
- A send that fails puts the drained events back in the outbox (`ledger.requeue_alerts(events)`) and re-raises, so an alert is never lost silently.
- A template or variable error (`TemplateError`) is not caught. It is a bug in the store repo, and it must fail loudly.

## Allowed dependencies
`autolist.core`, `autolist.channels`.

## Not responsible for
- Deciding thresholds or the cap (core and `store.yaml`).
- Wording (store repo `agent/replies`).
- When to call it. In phase 0 the P0-09 spike calls it. In phase 1 the orchestrator calls it after every job step.

## Acceptance criteria (P0-09, from `tasks/phase-0.md`)
1. Ledger seeded to 29.90, then a 0.20 entry: exactly one `cost_alert` is sent to the owner, with month_spend 30.10, monthly_cap 60.00, next_threshold 40.00 and the correct split.
2. A second entry right after sends nothing.
3. A simulated entry that brings the month to 60.00 sends exactly one `budget_cap_reached`, and the next `authorize()` is refused.
4. A send failure leaves the events in the outbox (the next call sends them).
5. Live: the P0-09 spike runs once through the `live` workflow. It uses an in-memory ledger, makes no paid calls and does no store writes. It sends criteria 1 and 3 as real emails from the agent mailbox to the owner, and the report records the Gmail ids.

## Entrypoints (P1-03, behaviour approved in `infra/SPEC.md` on 2026-11-14)
Files: `entrypoints.py` (Starlette app, wiring only) and `tasks_queue.py` (Cloud Tasks).

Threads: every blocking Gmail call (push polling, watch renewal, the mail sender) runs in a worker thread, and the Gmail client is taken inside that thread (one client per thread; httplib2 is not thread-safe). Live 30.11.2026: a client taken on the event loop was shared by parallel pushes, which led to mixed-up responses and a segfault that killed the instance. Stuck claims are taken up by every push and by the daily `/cron/renew-watch` (a backstop for a day with no push). Each one is reported to the developer through a `developer_alert` task.

Caller gate (security review 22.11.2026, H1): every request is checked with `core.caller`. Only `gcp.invoker_service_account` may call any path; `gcp.health_callers` may also call `/health`. With `gcp.caller_check: log` the caller and the verdict are logged and nothing is refused. With `enforce`, anyone else gets 403. An unset invoker always gets 403. `log` comes first, until the callers' `email` claim is seen in real logs (rule 6).

| Route | Behaviour |
| --- | --- |
| `GET /health` | Returns the injected health report; 503 when it is not ok. |
| `POST /events/gmail` | Refuses a body that is not a Pub/Sub push (400). Otherwise calls `channels.email.inbox.poll_accepted` and enqueues one `/tasks/job` task per accepted message. |
| `POST /cron/renew-watch` | Calls `channels.email.inbox.renew_watch` and returns the new expiry. |

- **Where the logic lives:**
  - Reading the mailbox history, claiming message ids and verifying the sender are in `channels`.
  - The cursor and the claimed ids are in `core.state_store` (Firestore).
  - This module only connects them to the queue.
- **Duplicates:** a message id is claimed before anything else happens. A repeated push finds it claimed and enqueues nothing.
- **Rejected senders** are recorded with the reason and get no reply.
- **Not yet here:** `/tasks/job` and `/cron/watchdog` arrive with the job runner (P1-04). Until then the push subscription is not created, so no owner email is accepted and then left unanswered.
- **Authentication** is Cloud Run's: the service is not public, and only the invoker service account can call it.

## Job runner (P1-04, fast track; behaviour approved in `docs/fast-track-pipeline.md`, 14–15.11.2026)
Files, one step each, wiring only:
| File | What it wires |
| --- | --- |
| `runtime.py` | `Runtime` (every dependency, built once per process) and send helpers: record sent ids on the job, open the job's own thread on its first email, `developer_alert` with the detail redacted like a log line. |
| `intake_step.py` | A new owner email: receipt-thread reply → `reply_in_product_thread`; in a thread the agent answered without a job, the exact command `cancel` → `nothing_to_cancel`, before any parse (nothing opens, also after `clarify_products`); `parse_request`; no product → `no_product_found`, or `nothing_to_cancel` when that reply holds a cancel word; more than `agent.max_products_per_email` → `too_many_products`; unclear products, unassigned photos, or model questions with several products → `clarify_products` (no job). Otherwise one job per product, one `received` in the original thread, then per job: missing/unquoted required details or model questions → `NEEDS_INFO` + `needs_info` in the job's own thread; else the duplicate check, then `GENERATING` and a `generate` task. |
| `duplicate_check.py` | Before `GENERATING`: the store already has the model → `duplicate_found` in the original thread, `CANCELLED` (reason `duplicate model`). No paid call is made for it. |
| `generate_step.py` | `write_listing` (a failed check fails the job); the photos re-read from the owner's email and guarded again; image 1 = postprocess (free); image 2 = `image_main` on the job's photos, postprocessed. Any image error (402 included) → image 1 and a developer alert. `build_preview`, the image-note fragment, send, record the version with the preview's gmail id, `AWAITING_APPROVAL`. |
| `watchdog.py` | Active past `agent.job_step_timeout_s` → `FAILED` (`failed` + developer alert). Waiting with no change for `agent.expire_after_days` → `EXPIRED` + `expired`. |
| `job_runner.py` | `run_task(rt, payload)`: `email_received` and `generate`. A step error after a job exists fails the job: `failed`, or `failed_budget` when the monthly cap refused the call (`CostCapExceeded.monthly`), plus a developer alert. Nothing is retried. A reply in a job thread raises `ReplyHandlingNotReady` after a developer alert, until reply handling lands (next PR). |

Entrypoints: `POST /tasks/job` (400 on a body without `event`, 500 on a step error, logged) and `POST /cron/watchdog`.

Config used: `istores.catalog_page_size` (new, store.yaml; observed 100 in P0-05), `agent.*`, `images.model`, `images.output_px`.

Acceptance (tests in `tests/orchestrator/`): P1-08 cases 2, 9, 10, 12, 13, 14 and the no-product, receipt-thread, budget, watchdog and redaction cases. Cases 1, 3, 4, 5 need reply handling and publish (next PR); 6 is covered by `channels` and the entrypoint tests.

### Replies and publish (P1-07, decision DEV 15.11.2026)
| File | What it wires |
| --- | --- |
| `reply_common.py`, `reply_approval.py`, `reply_images.py` | Split out of `reply_step.py` on 01.12.2026 (DEV: a focused refactor), with no change in behavior; the same tests pass. They hold the shared helpers (status line, mails in the job's thread, the signature check, the status reply), the approval (seen latest, a named version, a part of a version), and the image choices. |
| `reply_step.py` | Routes only. A reply in a job's own thread. Final job → `status_reply`. Exact commands (`agent_runtime.commands`): `approve` only in `AWAITING_APPROVAL` and only when In-Reply-To is the latest preview's Message-ID (an older preview → `approve_old_version`; no preview → `approve_reply_to_preview`), then `PUBLISHING` and a `publish` task; `cancel` from `NEEDS_INFO`/`AWAITING_APPROVAL` → `CANCELLED` + `cancelled`; `image_1`/`image_2` → a new version with the same text and both images (image 2 read back from the previous preview; none generated → `image_2_unavailable`), at most `agent.max_revision_rounds` new versions, then the developer. "מאשר" with other text → `approve_with_text`. A command in the wrong state → `status_reply`. Any other reply goes to `classify_reply`: `status` → `status_reply`; `other` → `out_of_scope`; `wording_or_image` → developer + `change_not_supported`; `unclear` → `reply_unclear` with the model's question; `facts` → `reply_facts.py`. |
| `reply_facts.py` | NEEDS_INFO: merge, ask again for what is missing, or the duplicate check and `GENERATING`. AWAITING_APPROVAL: merge and a new version; the text is written again only when a writer fact (name, model, barcode, keywords) changed; images are reused. A value without a quote is asked about, never used. A new name longer than `playbook.title.max_length.value` is not cut: the owner gets `needs_info` with `_title_too_long`, and no version is made. |
| `new_version.py` | A new version with the previous images (image 2 from the previous preview), the owner's image choice kept, at most `agent.max_revision_rounds` new versions. |
| `publish_step.py` | The latest version: image 1 from the owner's email (guarded, postprocessed) or image 2 from the agent's own sent preview (`fetch_own_attachment`); to the bucket for the upload only, deleted in `finally`; `create_hidden` (duplicate check, hidden + disabled, verify); `SAVED_HIDDEN` + `saved_hidden`. No SKU (decision 15.11). A verify mismatch fails the job; the product stays hidden and disabled. The publish task first takes `jobs.claim_publish`. If the claim is already taken (a retried task overlapping the first attempt), there is no POST: the developer gets `publish_already_claimed` and the task is skipped (L3). |

Store-repo texts used: `agent/commands.yaml`, `agent/state_labels.yaml`, replies `approve_with_text`, `approve_reply_to_preview`, `image_2_unavailable` (drafts for DEV).

### Texts fail closed, cost alerts wired (DEV 15.11.2026)
- Prompts (`llm.prompt_loader`) and reply templates (`channels.templates`) are used only with `status: approved` or `approved_dev` (`core.text_status`). A draft, a missing status or `not-written` is refused. `AUTOLIST_ALLOW_DRAFTS=1` lets a live eval read a draft; `orchestrator.main` refuses to start while it is set.
- `job_runner.run_task` sends the cost alerts after every step, whether the step succeeds or fails: at most one `cost_alert`, or `budget_cap_reached` at the cap (`cost_alerts.deliver_cost_alerts`). If the send fails, the events go back to the ledger and are sent after the next step. The step itself is not failed.
- `/health` also loads every prompt and reply template the service uses (`main.PROMPTS_IN_USE`, `REPLIES_IN_USE`, the signature). A refused or missing text makes the deploy check fail, instead of the first owner email that needs it.


### P1-08 findings (first live session, 15.11.2026; DEV approved the fixes)
- **Approval binding:** "מאשר" approves the latest version when the reply answers any agent email of the same thread sent at or after the latest preview. It no longer has to be the preview email itself: the owner answers the last email he got. The check uses `channels.email.own_sent`: the answered message must be `SENT` from the agent mailbox, in the reply's thread, and its send time is compared with the previews' send times. A message sent before the latest preview → `approve_old_version` with the version the owner saw. No agent email matched → `approve_reply_to_preview`.
- **Open points:** the writer's open points are no longer shown to the owner (`review.preview`). He answered them and got "לא הובן", because the fast track cannot use those answers (a loop). Taking such details is the next change (owner details for the writer).
- **Quote headers:** a reply's quote header that Gmail wrapped over two lines is cut (`channels.email.reader`).

- **Owner details (DEV request 15.11.2026):** facts the owner states that have no field (size, material, use, what it does) are kept as `detail` facts, each with an exact quote (`core.facts.owner_details`), from the first email and from replies. The writer gets them as facts. A new detail in a reply rewrites the text, but not the images. The item code (`item_code`) is sent as the SKU and checked for duplicates (B-03). The prompt side is `extract_request` v3 and `classify_reply` v2 (drafts until DEV approves).
- **A NEEDS_INFO answer with nothing missing:** the open question was the model's own, for example the photo check (`extract_request` v3 rule 11a), and the reply answers it ("כן"). The job goes on to the duplicate check and `GENERATING`, instead of `reply_unclear`. The preview shows the photo, and the owner can still cancel.
- **An answer to a clarifying question (DEV 15.11.2026):** when the agent asked a question and opened no job (`clarify_products`, `no_product_found`, `too_many_products`), the owner's answer is read together with his earlier messages in that thread (`channels.email.thread_reader`, `intake_step.with_thread_context`). The texts are joined in order with a separator; the attachments follow in the same order, and so do the photo indexes. The job keeps every source message (`Job.more_source_gmail_ids`), so the photos are re-read the same way. Every message passes the sender, DKIM and DMARC checks again, and the agent's own messages are skipped. The owner never has to resend.
- **A model or an item code (DEV 15.11.2026, JOB-1002):** the playbook's required key `model_or_item_code` is met by either one (`core.facts.present_keys`). When there is no model, the item code fills the store's model field, the preview and the writer's model line (`core.facts.store_model`), and the duplicate check uses it. Only when both are missing is the owner asked, once.
- **Categories (DEV 15.11.2026):** `category_step.choose_for` reads the store list (read-only) and chooses when the text is written. The preview shows the names, or the `_category_none` fragment. A category the owner names in a reply (`category_hint`) chooses again, and the new version keeps the text and the images. The create sends `product_category` (observed in P1-02), and the verifier checks that every chosen id came back.
- **Sale price (DEV 15.11.2026, `core/sale.py`, `sale_step.py`):**
  - A sale exists only when the owner stated a sale price. It starts on the publish day, in the store timezone.
  - Its end is one explicit date in the owner's words ("30.11", "30.11.26", "30/11/2026"; no year means this year). Words, two dates, an impossible date or a past date mean the end is missing.
  - A missing end adds "תאריך סיום המבצע" to the questions. A sale price not below the price sends `sale_price_not_below`.
  - Either one keeps the job from generating (NEEDS_INFO). While waiting for approval, it saves the facts but makes no version, and "מאשר" asks again. So a version never shows a sale that would not be sent.
  - "בלי מבצע" removes every sale fact.
  - On create the store gets `product_special` (P1-02 shape), and the verifier checks price and dates. A sale whose end passed between approval and publish fails the job and is never sent.
- **Lifestyle image on request (DEV 15.11.2026):**
  - It is made only when `lifestyle_requested`. That comes from the first email (extract v4), a free reply (classify v4) or the exact command "תמונת אווירה".
  - It uses `image_lifestyle` with scene rules from the playbook (no people, nothing added), is attached as `image-3.jpg`, and is marked on the version.
  - Later versions take it back from the previous preview; it is never made again. "בלי תמונת אווירה" drops it.
  - A failure sends `lifestyle_unavailable`, and the preview says "לא נוצרה".
  - On create it goes as `images` (create only, P1-02), and the verifier checks it is on the store CDN.
  - Every uploaded image is deleted after the create.
- **One thread per product (DEV 22.11.2026):**
  - The first product of an owner email continues in the owner's own thread, with subject "Re: <his subject>". Every later product opens one thread of its own, with the fixed subject `_thread_subject` ("[job id] product name").
  - Every email of a job goes in its thread with that subject, and answers the newest message of the thread (`In-Reply-To`): the owner's latest reply, or the agent's last email.
  - So two products make two threads, also after a clarifying question. A reply in the owner's thread belongs to the first product.
- **The owner's own name (DEV 22.11.2026):**
  - A name in a reply to a preview becomes the exact title (`title_override`). Only surrounding quotes are removed, and line breaks become spaces. It is never rewritten or style-checked, so "!" and test markings are his choice.
  - The name in the first email is still written by `write_title`.
  - A later rewrite of the text keeps his name.
- **Image reuse changed (DEV 22.11.2026): nothing is stored.**
  - The earlier image comes back from the earlier job's own preview email (`image-2.jpg`, `image-3.jpg`).
  - Candidates are earlier jobs with the same store model, newest first, at most 5. They are matched by role, prompt, image model and photo hashes; the photos are re-read from each candidate's source email.
  - "תמונת אווירה" while one is attached makes a new one (`fresh`).
  - The bucket keeps only the publisher's short-lived uploads.
- **Cancel in free wording (DEV 22.11.2026, `cancel_step.py`):**
  - A reply that is not an exact command but has a cancel word ("בטל", "ביטול") goes to `resolve_cancel` v1 (classify model).
  - The model gets the list of every job of the same owner email, with the job of this thread marked. It returns which ones to cancel, or "not a cancel" ("בטל את המבצע", "אל תבטל"). Not a cancel means the reply goes on as before.
  - Only NEEDS_INFO and AWAITING_APPROVAL jobs are cancelled. One `cancelled_list` answer goes to the thread the owner wrote in, listing every named job with its state. When it is unclear which products are meant, `cancel_which` is sent and nothing is cancelled.
  - Works in an old receipt thread too. Approval is never resolved this way.
- **Rename from the owner's own text (live 22.11.2026):**
  - The model returned the name without brackets and commas, so the exact title is now read from the reply text. That is the quoted text holding the name's quote, or, without quotation marks, from the quote to the end of its line.
  - Other facts the model read out of the name (a model, a material) are dropped.
- **Developer alerts never raise (live 22.11.2026):** an alert that cannot be sent is logged as `developer alert not sent`, with the same redacted detail. The real failure stays the one that is raised and logged.
- **One Gmail client per thread:** httplib2 is not thread-safe, and the push handler and the job steps run in parallel. This is the suspected cause of the 22.11 Gmail timeouts.
- **Duplicate check by model or SKU (DEV 22.11.2026):**
  - The owner's model and item code are each compared with the store's model and SKU: exact after trimming spaces, ignoring case. An empty store field never matches.
  - Q9001 was missed before this: in the store it is model "Atlas", SKU "Q9001". A variant such as "Q9003LG" is another product.


## Approval in the owner's words (DEV 01.12.2026)
DEV: the agent works for the owner and leads him, without rigid rules. He always sees the final product before it is saved. He may approve all of a version he saw, or part of it.
- **Hard limits kept:**
  - only what he saw is saved;
  - hidden and disabled;
  - products the system did not create are never touched;
  - cost caps;
  - text he forwards (an invoice, a supplier email) is data, never his instruction.
- **Exact "מאשר":** as before. The latest version as shown, if he answered a mail sent at or after its preview (`_not_seen_latest`).
- **`approve` in his words, with nothing new:** `_save` records `Job.approved` (version, main image, lifestyle) and goes to `PUBLISHING`.
  - The latest version needs the same "seen the latest" check.
  - A version named by number ("מאשר גרסה 2") needs its preview to have been sent. Its `JobVersion.facts` snapshot (price, quantity, sale he saw) becomes the job's facts.
  - A version made before snapshots existed is approved only while it is the latest (`approve_old_version`).
  - The main image must be one attached to that version. Keeping a lifestyle image the version did not have is a question (`_no_lifestyle_in_version`). An unknown version is a question (`_unknown_version`).
- **`approve` with something new** (facts, wording, a new lifestyle image): handled as that change, which makes a new version with a preview. Nothing is saved.
- **`choose_images`** ("להעלות רק את 2 ואת 3"): a new version with that choice. Nothing new is made, and the images are read back from the preview. A choice the latest preview already shows gets `_already_shown`.
- **Publish:** `publish_step.approved(job)` returns the approved version and its images. A job approved before 01.12 is the latest version as shown. The receipt `saved_hidden` lists the images saved (`_saved_images`, `_saved_images_with_lifestyle`).
- **Tests:** `tests/orchestrator/test_approval_in_words.py` replays the live thread of 01.12.2026.

## Phase 3: invoice batch — status: proposed (P3-01, 07.12.2026, awaiting DEV)
Plan: store `tasks/phase-3.md` (D1-D7, DEV 29-30.11.2026).
- **Routing (`intake_step`).** A spreadsheet attachment → `batch_step.open_batch`. The text of the same email is the owner's changes, by row number, model or name.
- **Model (`core/models.py`).** `Batch(batch_id, thread_id, source_gmail_id, sheet_rows_total, next_row, job_ids: list[str] in row order, versions: list[BatchVersion], state)` and `BatchVersion(number, job_versions: dict[job_id, int], digest_gmail_ids, sent_at)`. `Job.batch_id`. A job of a batch has no thread of its own: every mail goes to the batch thread.
- **Open.** Parse, then take rows `next_row .. next_row + max_rows`. Then one row-reading call (`extract_invoice_rows`, Haiku, strict JSON, quotes from invoice cells or from the owner's text; the price only from the owner's text). Then one job per row.
  - Before any paid call, the estimate (rows × the per-product estimate in `costs.estimates`) is checked against `costs.per_batch_cap`. Over the cap → one email with the estimate. Nothing is made.
- **Generate.** Each job is generated as on the fast track (text, main image; a lifestyle image only on request). When all jobs of the batch are ready, one digest goes out. A job that fails is listed in the digest as "לא הוכן: <reason>". It never blocks the others.
- **Answer (`batch_reply_step`, prompt `classify_batch_reply`).** The answer covers all rows, some rows (row, model or name), changes per row, cancel per row, no approval, or continuing past the rows already made.
  - **Rows approved, nothing new** → `reply_approval.save` per job, with that job's version pinned in the latest batch version. A row without a price is not saved; the receipt says why.
  - **Rows with changes** → new versions of those jobs only, then a new batch version with the other rows pinned as they were. Approvals in the same message apply only to unchanged rows he saw.
  - **An older digest is never approved by default.** "מאשר גרסה N" approves batch version N.
- **Receipt.** One email lists every row with its result (saved hidden with the product id / not saved, and why / cancelled).
- **Continue.** "המשך" (or yes to the question) opens the next rows as a new batch version in the same thread, again with the cap check.
- **Security.** The whitelist is applied in the parser. The writer's fact check refuses a number equal to a dropped value; the parser passes their values only to the checker, in memory, never to a model, log or email. The batch digest and receipt go to the owner only.
- **Acceptance (synthetic invoice, generic values).**
  1. 12 rows, max 10 → 10 jobs, a digest with 10 sections and "נותרו עוד 2"; "המשך" → 2 more.
  2. "מאשר הכל" with two rows without a price → 8 saved, 2 "לא נשמר: חסר מחיר".
  3. "3: מחיר 450, מאשר 1,2" → rows 1 and 2 saved; row 3 gets a new version and batch v2.
  4. "בטל 4" → row 4 cancelled; the others unchanged.
  5. A cost estimate over the cap → nothing generated.
  6. No value of a dropped column appears in any email, log record or prompt (a search over the whole fake run).
  7. One row failing does not block the digest.
