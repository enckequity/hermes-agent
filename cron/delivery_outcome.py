"""Write a queued cron delivery's terminal outcome back onto the run that queued it.

An agent run hands its send to ``cron.delivery_queue`` and books ``last_status =
"delivery_queued"`` / ledger ``delivery_outcome = "queued"``. Once a gateway drain sends,
refuses, suppresses or fences the send ``unknown``, the job record and the execution
ledger must carry the real result (main's inline ``ok``/``delivered`` and
``delivery_failed``/``failed`` + ``last_delivery_error``); otherwise ``hermes cron list``
says "delivery still in progress" forever and refused sends never surface.

Both sides call :func:`settle_queued_delivery`: the drain right after it terminalizes a
row, and the run right after its own bookkeeping (a drain can finish before the run's
``mark_job_run`` lands). Every write is fenced on the execution id, so the call is
idempotent and never rewrites a later run's status.

A send the queue does not own (a lane a plugin settles asynchronously, such as a live-owner
receipt) has no queue row. For those, the ``cron_delivery_outcome`` plugin hook answers the
outcome, and the cron tick asks again for every job whose last run is still pending
(:func:`settle_pending_deliveries`), so a send settled after the run's bookkeeping still lands.
"""
from __future__ import annotations

import copy
import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Queue terminal status -> ledger delivery_outcome. ``unknown`` (owner died mid-send, never
# retried) is surfaced as a failure: the user cannot be told the result arrived.
_LEDGER_OUTCOME = {
    "delivered": "delivered", "suppressed": "suppressed", "failed": "failed", "unknown": "failed",
}


# Plugin hook answering the outcome of a send that has no queue row (see the module docstring).
DELIVERY_OUTCOME_HOOK = "cron_delivery_outcome"
_HOOK_OUTCOMES = frozenset({"delivered", "failed", "suppressed"})


def _hook_terminal(job_id: str, execution_id: str) -> Optional[tuple[str, Optional[str]]]:
    """``(ledger_outcome, delivery_error)`` from the first plugin that answers for a send with no
    queue row, else None (no plugin, nothing pending, or still in flight)."""
    from hermes_cli.plugins import has_hook, invoke_hook

    if not has_hook(DELIVERY_OUTCOME_HOOK):
        return None
    from cron.jobs import get_job

    job = get_job(str(job_id))
    pending = (job or {}).get("last_delivery_queued")
    if not pending:
        return None
    for answer in invoke_hook(DELIVERY_OUTCOME_HOOK, job_id=str(job_id), execution_id=str(execution_id),
                              job=copy.deepcopy(job), pending=copy.deepcopy(pending)):
        if not isinstance(answer, dict) or answer.get("outcome") not in _HOOK_OUTCOMES:
            continue
        if answer["outcome"] != "failed":
            return answer["outcome"], None
        return "failed", str(answer.get("error") or "delivery failed")
    return None


def _settle_job_record(job_id: str, execution_id: str, delivery_error: Optional[str]) -> bool:
    """Stamp the outcome onto the job only while *execution_id* is still its current run:
    the ledger's latest attempt for the job AND (agent jobs) the job's latest recorded completion."""
    from cron.executions import latest_execution
    from cron.jobs import _with_job, save_jobs
    from cron.jobs_error_text import sanitize_persisted_error

    # The queue row is redacted but not length-bounded; jobs.json gets the same cap as every
    # other last_delivery_error writer, and the no-op check compares the stored form.
    delivery_error = sanitize_persisted_error(delivery_error)
    latest = latest_execution(job_id)
    if latest is None or latest.get("id") != execution_id:
        return False

    def apply(jobs, _i, job):
        completions = job.get("canonical_completions") or []
        # A no_agent (script) run records no canonical_completions: the ledger fence above is its run identity.
        if not job.get("no_agent") and (not completions or completions[-1] != execution_id):
            return False
        status, error = job.get("last_status"), delivery_error
        if status == "delivery_queued":
            status = "delivery_failed" if error else "ok"
        elif job.get("last_delivery_error"):
            # The run already booked a failure on another target: a later success never erases it.
            error = job["last_delivery_error"]
        # The handoff is over: ``cron list`` stops reporting it as still in progress.
        if (status, error, job.get("last_delivery_queued")) == (job.get("last_status"), job.get("last_delivery_error"), None):
            return True
        job["last_status"] = status
        job["last_delivery_error"] = error
        job["last_delivery_queued"] = None
        save_jobs(jobs)
        return True

    return bool(_with_job(job_id, apply, missing=False))


def _terminal(execution_id: str, job_id: Optional[str] = None) -> Optional[tuple[str, Optional[str]]]:
    """``(ledger_outcome, delivery_error)`` once the queue row (or, with no row, the plugin that owns
    the send) is terminal, else None."""
    from cron.delivery_queue import get_status

    row = get_status(str(execution_id))
    if not row and job_id:
        return _hook_terminal(str(job_id), str(execution_id))
    if not row or row["status"] not in _LEDGER_OUTCOME:
        return None
    delivery_error = None
    if row["status"] in ("failed", "unknown"):
        delivery_error = str(row.get("error") or f"delivery {row['status']}")
    return _LEDGER_OUTCOME[row["status"]], delivery_error


def settled_outcome(execution_id: str, job_id: Optional[str] = None) -> Optional[str]:
    """The ledger outcome a drain (or the owning plugin) already reached for *execution_id* (None while queued)."""
    terminal = _terminal(execution_id, job_id)
    return terminal[0] if terminal else None


def settle_queued_delivery(job_id: Optional[str], execution_id: Optional[str]) -> bool:
    """Apply the queue's terminal outcome for *execution_id*; False while still in flight."""
    if not job_id or not execution_id:
        return False
    terminal = _terminal(str(execution_id), str(job_id))
    if terminal is None:
        return False
    from cron.executions import settle_delivery_outcome

    settle_delivery_outcome(str(execution_id), terminal[0])
    _settle_job_record(str(job_id), str(execution_id), terminal[1])
    return True


def settle_quietly(job_id: Optional[str], execution_id: Optional[str]) -> None:
    """Bookkeeping failure must not undo a terminal at-most-once send or fail its run."""
    try:
        settle_queued_delivery(job_id, execution_id)
    except Exception:
        logger.warning("Cron delivery %s: outcome write-back failed", execution_id, exc_info=True)


def settle_pending_deliveries() -> int:
    """Settle every job whose last run's send a plugin has since terminalized (called each cron tick).

    Only with a ``cron_delivery_outcome`` plugin loaded; every write is fenced on the run's execution
    id like any other settle, so a later run is never rewritten."""
    from hermes_cli.plugins import has_hook

    if not has_hook(DELIVERY_OUTCOME_HOOK):
        return 0
    from cron.delivery_queue import get_status
    from cron.executions import latest_executions
    from cron.jobs import load_jobs

    pending = [job for job in load_jobs() if job.get("last_delivery_queued")]
    scripts = [job.get("id") for job in pending if job.get("no_agent")]
    latest = latest_executions(scripts) if scripts else {}
    settled = 0
    for job in pending:
        # The run the job record belongs to now: a script job's latest ledger row, else its last completion.
        if job.get("no_agent"):
            current = (latest.get(job.get("id")) or {}).get("id")
        else:
            current = (job.get("canonical_completions") or [None])[-1]
        if not current or get_status(str(current)):
            continue  # the queue's own drain settles a send it owns
        try:
            settled += bool(settle_queued_delivery(job.get("id"), current))
        except Exception:
            logger.warning("Cron job %s: delivery settle failed", job.get("id"), exc_info=True)
    return settled
