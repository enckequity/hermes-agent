"""cron_run_limits: a plugin sets a cron run's own turn and wall-clock budget, which only lowers the configured ones."""

import threading
import time
from types import SimpleNamespace

import pytest

from cron import scheduler


class _Agent:
    """Runs until interrupted, like a routine that never finishes."""

    def __init__(self, result=None, delay=None):
        self.stopped = threading.Event()
        self.result, self.delay = result, delay
        self.effects = []

    def run_conversation(self, prompt, task_id=None):
        if self.result is not None:
            return self.result
        if self.delay is not None:
            if not self.stopped.wait(self.delay):
                self.effects.append("finished")
            return {"final_response": "late"}
        self.started = time.monotonic()
        self.stopped.wait(30)
        return {"final_response": "", "interrupted": True, "completed": False}

    def interrupt(self, message=None):
        self.stopped_at = time.monotonic()
        self.stopped.set()


def _answers(monkeypatch, *answers):
    import hermes_cli.plugins as plugins
    seen = []

    def invoke_hook(name, **kw):
        if name != "cron_run_limits":
            return []
        seen.append(kw)
        return list(answers)
    monkeypatch.setattr(plugins, "invoke_hook", invoke_hook)
    return seen


def test_the_hook_is_a_valid_hook():
    from hermes_cli.plugins import VALID_HOOKS
    assert "cron_run_limits" in VALID_HOOKS


def test_the_lowest_valid_answer_wins_and_the_job_is_a_copy(monkeypatch):
    seen = _answers(monkeypatch, None, {"max_turns": 40}, {"max_turns": 25, "max_runtime_seconds": 600},
                    {"max_turns": True}, {"max_turns": "5"}, {"max_runtime_seconds": 0}, "nonsense")
    job = {"id": "a", "name": "n", "schedule": {"kind": "every"}}
    assert scheduler._plugin_run_limits(job, "a", "n") == {"max_turns": 25, "max_runtime_seconds": 600}
    seen[0]["job"]["name"] = "changed"
    assert job["name"] == "n" and seen[0]["job_id"] == "a" and seen[0]["job_name"] == "n"


def test_an_unreadable_plugin_layer_sets_no_limit(monkeypatch):
    import hermes_cli.plugins as plugins

    def broken(name, **kw):
        raise RuntimeError("discovery failed")
    monkeypatch.setattr(plugins, "invoke_hook", broken)
    assert scheduler._plugin_run_limits({"id": "a"}, "a", "n") == {}


def test_the_plugin_turn_limit_only_lowers_the_configured_one(monkeypatch):
    jc = SimpleNamespace(cfg={"agent": {"max_turns": 150}}, model="m")
    monkeypatch.setattr(scheduler, "_preflight_or_block", lambda *a: ("blocked",))
    _answers(monkeypatch, {"max_turns": 25, "max_runtime_seconds": 60})
    setup = scheduler._resolve_cron_agent_setup({"id": "a"}, "a", "n", jc)
    assert (setup.max_iterations, setup.plugin_max_turns, setup.max_runtime_seconds) == (25, 25, 60)
    _answers(monkeypatch, {"max_turns": 500})
    assert scheduler._resolve_cron_agent_setup({"id": "a"}, "a", "n", jc).max_iterations == 150
    _answers(monkeypatch)
    setup = scheduler._resolve_cron_agent_setup({"id": "a"}, "a", "n", jc)
    assert (setup.max_iterations, setup.plugin_max_turns, setup.max_runtime_seconds) == (150, None, None)


def test_a_run_that_used_up_the_plugin_turn_limit_fails_with_the_limit_that_stopped_it():
    setup = scheduler._CronAgentSetup(plugin_max_turns=500)
    stopped = {"final_response": "Partial.", "turn_exit_reason": "max_iterations_reached(150/150)"}
    error = scheduler._plugin_turn_limit_reached(setup, stopped)
    assert isinstance(error, scheduler.CronRunLimitReached)
    assert str(error) == "It reached its limit of 150 turns before it finished."
    assert scheduler._plugin_turn_limit_reached(scheduler._CronAgentSetup(), stopped) is None
    assert scheduler._plugin_turn_limit_reached(setup, dict(stopped, interrupted=True)) is None
    assert scheduler._plugin_turn_limit_reached(setup, {"final_response": "Done."}) is None


def _watch(agent, seconds, monkeypatch):
    monkeypatch.setattr(scheduler, "_cron_inactivity_seconds", lambda: 0)
    return scheduler._run_agent_with_watchdog(agent, "p", {"schedule": {"kind": "every"}}, "j", "Hourly", "t", None,
                                             max_runtime_seconds=seconds)


def test_the_runtime_limit_interrupts_the_run_at_its_deadline(monkeypatch):
    agent = _Agent()
    with pytest.raises(scheduler.CronRunLimitReached, match="limit of 1 minute of run time"):
        _watch(agent, 1, monkeypatch)
    assert agent.stopped.is_set() and agent.stopped_at - agent.started < 3


def test_work_still_running_at_the_deadline_is_stopped_before_its_side_effect(monkeypatch):
    agent = _Agent(delay=2.5)
    with pytest.raises(scheduler.CronRunLimitReached):
        _watch(agent, 1, monkeypatch)
    agent.stopped.wait(5)
    time.sleep(0.1)
    assert agent.effects == []


def test_a_run_that_finishes_in_time_returns_its_result(monkeypatch):
    assert _watch(_Agent(result={"final_response": "Done."}), 30, monkeypatch) == {"final_response": "Done."}


def test_without_a_limit_the_watchdog_runs_as_before(monkeypatch):
    assert _watch(_Agent(result={"final_response": "Done."}), None, monkeypatch) == {"final_response": "Done."}
