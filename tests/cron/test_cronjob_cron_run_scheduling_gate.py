"""A cron run with ``cron.allow_agent_scheduling`` off cannot change cron jobs through the cron tool on
any dispatch path, including a plugin's ``ctx.dispatch_tool``, which reaches the registry directly."""

from __future__ import annotations

import json

import pytest

import hermes_yaml as yaml
import tools.cronjob_tools  # noqa: F401  registers cronjob_manage, as a gateway process does
from cron import jobs
from hermes_constants import get_hermes_home
from tools.registry import registry


def _allow(value) -> None:
    home = get_hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    doc = {} if value is None else {"cron": {"allow_agent_scheduling": value}}
    (home / "config.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")


def _create(**extra) -> dict:
    return json.loads(registry.dispatch("cronjob_manage", {
        "action": "create", "name": "chained", "prompt": "check in", "schedule": "every 1h", **extra}))


@pytest.mark.parametrize("setting", [None, False])
def test_a_cron_run_cannot_create_a_job_when_agent_scheduling_is_off(monkeypatch, setting):
    _allow(setting)
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")

    result = _create()

    assert result.get("success") is False
    assert "allow_agent_scheduling" in json.dumps(result)
    assert [j for j in jobs.load_jobs() if j.get("name") == "chained"] == []


def test_a_cron_run_can_still_list_jobs(monkeypatch):
    _allow(False)
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")

    listed = json.loads(registry.dispatch("cronjob_manage", {"action": "list"}))

    assert "allow_agent_scheduling" not in json.dumps(listed)


def test_a_cron_run_cannot_change_an_existing_job(monkeypatch):
    _allow(False)
    job = jobs.create_job(prompt="check in", schedule="every 1h", name="kept")
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")

    for action in ("update", "pause", "remove", "run"):
        result = json.loads(registry.dispatch("cronjob_manage", {"action": action, "job_id": job["id"], "schedule": "every 2h"}))
        assert result.get("success") is False, action
    assert jobs.get_job(job["id"])["schedule_display"] == job["schedule_display"]


def test_a_cron_run_may_schedule_when_the_profile_allows_it(monkeypatch, make_cron_provider):
    _allow(True)
    provider = make_cron_provider(register_job=lambda job: None)
    monkeypatch.setattr("cron.scheduler_provider.resolve_cron_scheduler", lambda: provider)
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")

    assert _create().get("success") is not False
    assert [j["name"] for j in jobs.load_jobs() if j.get("name") == "chained"] == ["chained"]


def test_outside_a_cron_run_the_setting_does_not_apply(monkeypatch, make_cron_provider):
    _allow(False)
    provider = make_cron_provider(register_job=lambda job: None)
    monkeypatch.setattr("cron.scheduler_provider.resolve_cron_scheduler", lambda: provider)
    monkeypatch.delenv("HERMES_CRON_SESSION", raising=False)
    monkeypatch.setenv("HERMES_INTERACTIVE", "1")

    assert _create().get("success") is not False
