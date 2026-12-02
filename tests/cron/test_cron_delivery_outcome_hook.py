"""The cron_delivery_outcome plugin hook settles a cron send the delivery queue does not own.

A send with no queue row (a lane a plugin settles asynchronously, such as a live-owner receipt)
books ledger "queued" / job "delivery_queued". The owning plugin answers its outcome; bookkeeping,
the drain's settle and every cron tick write it back, fenced on the run's execution id.
"""
import json
from unittest.mock import patch

import pytest

from cron import delivery_outcome as outcome

EXEC, LATER = "e" * 32, "f" * 32


@pytest.fixture
def hook(monkeypatch):
    """A registered cron_delivery_outcome callback answering from `answers[execution_id]`."""
    answers, calls = {}, []

    def invoke_hook(name, **kwargs):
        assert name == "cron_delivery_outcome"
        calls.append(kwargs)
        answer = answers.get(kwargs["execution_id"])
        return [answer] if answer is not None else []

    monkeypatch.setattr("hermes_cli.plugins.has_hook", lambda name: name == "cron_delivery_outcome")
    monkeypatch.setattr("hermes_cli.plugins.invoke_hook", invoke_hook)
    return answers, calls


def job(last_status="delivery_queued", completions=(EXEC,), **extra):
    return {"id": "j1", "last_status": last_status, "last_delivery_error": None, "canonical_completions": list(completions),
            "last_delivery_queued": {"myplatform:chat": {"status": "queued", "delivery_id": "d1", "execution_id": EXEC}},
            **extra}


def run(record, latest=EXEC, queue_row=None, sweep=False):
    jobs, ledger, saved = [record], [], []
    with patch("cron.delivery_queue.get_status", return_value=queue_row), \
         patch("cron.jobs.get_job", side_effect=lambda job_id: next((j for j in jobs if j["id"] == job_id), None)), \
         patch("cron.jobs.load_jobs", return_value=jobs), \
         patch("cron.jobs._with_job", side_effect=lambda job_id, fn, missing=None: fn(jobs, 0, jobs[0])), \
         patch("cron.jobs.save_jobs", side_effect=lambda js: saved.append(json.loads(json.dumps(js)))), \
         patch("cron.executions.latest_execution", return_value={"id": latest}), \
         patch("cron.executions.latest_executions", return_value={"j1": {"id": latest}}), \
         patch("cron.executions.settle_delivery_outcome", side_effect=lambda e, o: ledger.append((e, o)) or True):
        seen = outcome.settled_outcome(EXEC, "j1")
        result = outcome.settle_pending_deliveries() if sweep else outcome.settle_queued_delivery("j1", EXEC)
    return result, ledger, saved, jobs[0], seen


def test_no_plugin_leaves_a_send_with_no_queue_row_queued(monkeypatch):
    monkeypatch.setattr("hermes_cli.plugins.has_hook", lambda name: False)
    result, ledger, saved, rec, seen = run(job())
    assert (result, ledger, saved, seen) == (False, [], [], None)
    assert run(job(), sweep=True)[0] == 0


def test_the_owning_plugin_settles_the_run_and_ends_the_handoff(hook):
    answers, calls = hook
    result, ledger, saved, rec, seen = run(job())  # still in flight: no answer
    assert (result, ledger, saved, seen) == (False, [], [], None)
    answers[EXEC] = {"outcome": "delivered"}
    result, ledger, saved, rec, seen = run(job())
    assert result is True and seen == "delivered" and ledger == [(EXEC, "delivered")]
    assert (rec["last_status"], rec["last_delivery_error"], rec["last_delivery_queued"]) == ("ok", None, None)
    assert calls[-1]["job_id"] == "j1" and calls[-1]["pending"] == job()["last_delivery_queued"]


def test_a_failed_answer_is_booked_with_its_reason_and_another_targets_error_is_kept(hook):
    answers, _ = hook
    answers[EXEC] = {"outcome": "failed", "error": "owner refused the turn"}
    result, ledger, saved, rec, seen = run(job())
    assert ledger == [(EXEC, "failed")] and rec["last_status"] == "delivery_failed"
    assert rec["last_delivery_error"] == "owner refused the turn" and rec["last_delivery_queued"] is None
    answers[EXEC] = {"outcome": "delivered"}
    mixed = job(last_status="delivery_failed", last_delivery_error="telegram: chat not found")
    rec = run(mixed)[3]
    assert (rec["last_status"], rec["last_delivery_error"], rec["last_delivery_queued"]) == (
        "delivery_failed", "telegram: chat not found", None)


def test_answers_that_are_not_an_outcome_are_ignored(hook):
    answers, _ = hook
    for bad in ({"outcome": "sent"}, {"status": "delivered"}, "delivered"):
        answers[EXEC] = bad
        assert run(job())[:3] == (False, [], [])


def test_a_later_run_is_never_rewritten(hook):
    answers, _ = hook
    answers[EXEC] = {"outcome": "delivered"}
    result, ledger, saved, rec, seen = run(job(), latest=LATER)
    assert ledger == [(EXEC, "delivered")] and saved == [] and rec["last_status"] == "delivery_queued"
    assert run(job(completions=(EXEC, LATER)))[2] == []


def test_each_tick_settles_pending_runs_including_script_jobs(hook):
    answers, _ = hook
    answers[EXEC] = {"outcome": "delivered"}
    result, ledger, saved, rec, seen = run(job(), sweep=True)
    assert result == 1 and ledger == [(EXEC, "delivered")] and rec["last_delivery_queued"] is None
    assert run({**job(), "last_delivery_queued": None}, sweep=True)[0] == 0
    script = job(completions=(), no_agent=True)  # a script run records no canonical_completions
    result, ledger, saved, rec, seen = run(dict(script), sweep=True)
    assert result == 1 and (rec["last_status"], rec["last_delivery_queued"]) == ("ok", None)
    assert run(dict(script), latest=LATER, sweep=True)[:3] == (0, [], [])


def test_the_queue_owns_a_send_it_has_a_row_for(hook):
    answers, calls = hook
    answers[EXEC] = {"outcome": "failed", "error": "never asked"}
    result, ledger, saved, rec, seen = run(job(), queue_row={"status": "delivered"})
    assert result is True and ledger == [(EXEC, "delivered")] and calls == []
    assert run(job(), queue_row={"status": "pending"}, sweep=True)[:3] == (0, [], [])


def test_a_failing_settle_never_stops_the_tick(monkeypatch):
    import types
    from cron import scheduler_tick
    order = []
    sched = types.SimpleNamespace(logger=__import__("logging").getLogger("t"),
                                  _maybe_reap_dead_owners=lambda: order.append("reap"))
    with patch("cron.scheduler_authority.reconcile_pending"), patch("cron.bot_chat_legacy.drain_legacy_pending"), \
         patch("cron.delivery_outcome.settle_pending_deliveries", side_effect=RuntimeError("store busy")):
        scheduler_tick._pre_dispatch_housekeeping(sched, True)
    assert order == ["reap"]
    with patch("cron.scheduler_authority.reconcile_pending"), patch("cron.bot_chat_legacy.drain_legacy_pending"), \
         patch("cron.delivery_outcome.settle_pending_deliveries", side_effect=lambda: order.append("settle")):
        scheduler_tick._pre_dispatch_housekeeping(sched, False)
    assert order == ["reap", "settle", "reap"]


def test_the_hook_is_registered_and_bounded():
    from hermes_cli.plugins import VALID_HOOKS
    from hermes_cli.plugins_dispatch import _HOOK_TIMEOUT_BOUNDED_HOOKS
    assert "cron_delivery_outcome" in VALID_HOOKS and "cron_delivery_outcome" in _HOOK_TIMEOUT_BOUNDED_HOOKS
