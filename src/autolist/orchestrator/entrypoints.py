"""HTTP entrypoints of the service (infra/SPEC.md). Wiring only.

Authentication is done by Cloud Run: the service is not public. A second gate reads the caller
from the token Cloud Run checked: only the invoker account may call any path, and the deploy
check's accounts only ``/health`` (``gcp.caller_check``: ``log`` records the caller, ``enforce``
also answers 403). Handlers validate only the payload shape.
`/tasks/job` runs one job step (``job_runner.run_task``); `/cron/watchdog` runs the daily
watchdog. A step error is logged and answered with 500; Cloud Tasks does not retry (max 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from autolist.channels.email.inbox import poll_accepted, renew_watch
from autolist.core.caller import allowed, caller_email
from autolist.core.logging import get_logger
from autolist.core.models import StoreConfig
from autolist.core.state_store import ChannelStateStore, ProcessedMessages
from autolist.orchestrator.job_runner import run_task
from autolist.orchestrator.runtime import JOB_TASK_PATH, Runtime
from autolist.orchestrator.tasks_queue import TaskQueue
from autolist.orchestrator.watchdog import run_watchdog

log = get_logger(__name__)


@dataclass
class Deps:
    config: StoreConfig
    gmail: Callable[[], Any]  # builds the Gmail API service (reads secrets on first use)
    state: ChannelStateStore
    processed: ProcessedMessages
    queue: TaskQueue
    health: Callable[[], dict[str, Any]]
    runtime: Callable[[], Runtime]  # built on first use (reads secrets)
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


def create_app(deps: Deps) -> Starlette:
    email = deps.config.channels.email

    async def healthz(_: Request) -> JSONResponse:
        report = await run_in_threadpool(deps.health)
        return JSONResponse(report, status_code=200 if report.get("ok") else 503)

    async def gmail_push(request: Request) -> JSONResponse:
        # The push body only says "something changed"; the mailbox history is the source of truth.
        try:
            envelope = await request.json()
        except ValueError:
            envelope = None
        if not isinstance(envelope, dict) or "message" not in envelope:
            return JSONResponse({"error": "not a pub/sub push"}, status_code=400)
        return JSONResponse(await poll_and_queue())

    async def poll_and_queue() -> dict[str, Any]:
        # blocking Gmail and Firestore calls run off the event loop, so a long job step in
        # another request never delays the push acknowledgement. The Gmail client is made
        # inside the worker thread: httplib2 is not thread-safe, and a client taken on the
        # event loop was shared by parallel pushes (30.11.2026: mixed-up responses, KeyError
        # 'threadId', then a segfault that killed the instance)
        accepted, latest, recovered = await run_in_threadpool(
            lambda: poll_accepted(deps.gmail(), email, deps.state, deps.processed, deps.now())
        )
        queued = 0
        try:
            for msg in accepted:
                task = deps.queue.enqueue(
                    JOB_TASK_PATH,
                    {
                        "event": "email_received",
                        "gmail_id": msg.message_id,
                        "thread_id": msg.thread_id,
                        "rfc_message_id": msg.rfc_message_id,
                    },
                )
                deps.processed.set_outcome(msg.message_id, "queued", task=task)
                queued += 1
        except Exception:
            # not queued: released, and the cursor stays, so Pub/Sub's retry handles them
            for msg in accepted[queued:]:
                deps.processed.release(msg.message_id)
            raise
        if latest is not None:
            deps.state.set_history_id(latest)
        if recovered:
            # the developer hears about every message that was stuck (DEV 01.12.2026)
            deps.queue.enqueue(
                JOB_TASK_PATH,
                {
                    "event": "developer_alert",
                    "kind": "stale_mail_recovered",
                    "detail": ", ".join(recovered),
                },
            )
        return {"accepted": len(accepted), "recovered": len(recovered)}

    async def cron_renew_watch(_: Request) -> JSONResponse:
        topic = f"projects/{deps.config.gcp.project_id}/topics/{email.pubsub_topic}"
        expires_ms = await run_in_threadpool(lambda: renew_watch(deps.gmail(), topic, deps.state))
        expires = datetime.fromtimestamp(expires_ms / 1000, tz=UTC).isoformat()
        log.info("gmail watch renewed", extra={"expires": expires})
        # a daily poll as a backstop: a stuck message is taken up even on a day with no push
        polled = await poll_and_queue()
        return JSONResponse({"watch_expires": expires, **polled})

    async def task_job(request: Request) -> JSONResponse:
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or not isinstance(payload.get("event"), str):
            return JSONResponse({"error": "not a job task"}, status_code=400)
        try:
            # a job step makes blocking calls for minutes: its own thread and event loop
            result = await run_in_threadpool(lambda: asyncio.run(run_task(deps.runtime(), payload)))
        except Exception:
            log.exception("job task failed", extra={"event": payload.get("event")})
            return JSONResponse({"error": "step failed"}, status_code=500)
        return JSONResponse(result)

    async def cron_watchdog(_: Request) -> JSONResponse:
        return JSONResponse(await run_in_threadpool(run_watchdog, deps.runtime()))

    gcp = deps.config.gcp

    async def caller_gate(request: Request, call_next: RequestResponseEndpoint) -> Response:
        if gcp.invoker_service_account is None:
            log.error("caller refused: gcp.invoker_service_account is not set")
            return JSONResponse({"error": "forbidden"}, status_code=403)
        email = caller_email(request.headers)
        ok = allowed(request.url.path, email, gcp.invoker_service_account, gcp.health_callers)
        log.info(
            "caller",
            extra={"path": request.url.path, "caller": email or "-", "allowed": ok},
        )
        if not ok and gcp.caller_check == "enforce":
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return await call_next(request)

    return Starlette(
        middleware=[Middleware(BaseHTTPMiddleware, dispatch=caller_gate)],
        routes=[
            Route("/health", healthz, methods=["GET"]),
            Route("/events/gmail", gmail_push, methods=["POST"]),
            Route("/cron/renew-watch", cron_renew_watch, methods=["POST"]),
            Route(JOB_TASK_PATH, task_job, methods=["POST"]),
            Route("/cron/watchdog", cron_watchdog, methods=["POST"]),
        ],
    )
