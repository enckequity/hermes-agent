"""Tests for the Kanban policy hooks ``kanban_respawn_guard`` and ``transform_kanban_worker_launch``.

Both are the decision-bearing exceptions to the Kanban observer hooks: the dispatcher asks them on the
spawn path, takes the first valid answer, and fails open (an error or a malformed answer changes nothing).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_dispatch as kbd
from hermes_cli.plugins import get_plugin_manager


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


@pytest.fixture
def hooks():
    """Register callbacks on the live plugin manager for one test."""
    mgr = get_plugin_manager()
    saved = {k: list(v) for k, v in mgr._hooks.items()}

    def add(name, fn):
        mgr._hooks.setdefault(name, []).append(fn)
    try:
        yield add
    finally:
        mgr._hooks = saved


def _crashed(conn, failures=1):
    tid = kb.create_task(conn, title="t", assignee="w")
    kb.claim_task(conn, tid)
    kbd._record_task_failure(conn, tid, error="worker exited", outcome="crashed", release_claim=True, end_run=True)
    conn.execute("UPDATE tasks SET consecutive_failures = ? WHERE id = ?", (failures, tid))
    return tid


def test_a_respawn_guard_hook_holds_a_crashed_card_with_its_reason(kanban_home, hooks):
    seen = []

    def backoff(task_id, lane, consecutive_failures, latest_run, **_):
        seen.append((task_id, lane, consecutive_failures, latest_run["outcome"]))
        wait = min(900, 60 * 2 ** min(consecutive_failures - 1, 10))
        if latest_run["outcome"] in ("crashed", "timed_out") and time.time() - latest_run["ended_at"] < wait:
            return "crash_backoff"
        return None

    hooks("kanban_respawn_guard", backoff)
    conn = kbc.connect()
    try:
        tid = _crashed(conn, failures=2)
        assert kbd.check_respawn_guard(conn, tid) == "crash_backoff"
        assert kbd.check_respawn_guard(conn, tid, lane="review") == "crash_backoff"
        assert seen[0] == (tid, "ready", 2, "crashed")
    finally:
        conn.close()


def test_without_a_hook_or_with_a_broken_one_the_guard_is_unchanged(kanban_home, hooks):
    conn = kbc.connect()
    try:
        tid = _crashed(conn)
        assert kbd.check_respawn_guard(conn, tid) is None
        hooks("kanban_respawn_guard", lambda **_: 1 / 0)
        hooks("kanban_respawn_guard", lambda **_: "")
        hooks("kanban_respawn_guard", lambda **_: {"hold": True})
        assert kbd.check_respawn_guard(conn, tid) is None
        assert kbd.check_respawn_guard(conn, "t_missing") is None
    finally:
        conn.close()


def _task():
    return SimpleNamespace(id="t_1", assignee="w")


def test_a_launch_hook_amends_argv_and_env_but_not_the_interpreter_or_the_pins(hooks):
    cmd = [sys.executable, "-m", "hermes_cli.kanban_worker_client"]
    env = {"HERMES_KANBAN_TASK": "t_1", "HERMES_KANBAN_BOARD": "main", "HERMES_PROFILE": "w", "PATH": "/bin"}
    hooks("transform_kanban_worker_launch", lambda argv, env, **_: {
        "argv": [argv[0], "-P", *argv[1:]],
        "env": {**env, "PYTHONSAFEPATH": "1", "HERMES_KANBAN_BOARD": "other", "HERMES_TUI": "1"},
    })
    new_cmd, new_env = kbd._transform_worker_launch(_task(), "main", cmd, env, "/tmp")
    assert new_cmd == [sys.executable, "-P", "-m", "hermes_cli.kanban_worker_client"]
    assert new_env["PYTHONSAFEPATH"] == "1" and new_env["HERMES_KANBAN_BOARD"] == "main"
    assert "HERMES_TUI" not in new_env
    assert cmd == [sys.executable, "-m", "hermes_cli.kanban_worker_client"]  # the caller's list is not mutated


def test_a_launch_hook_cannot_swap_the_interpreter_and_failures_launch_unchanged(hooks):
    cmd = [sys.executable, "-m", "hermes_cli.kanban_worker_client"]
    env = {"PATH": "/bin"}
    assert kbd._transform_worker_launch(_task(), None, cmd, env, None) == (cmd, env)
    hooks("transform_kanban_worker_launch", lambda **_: 1 / 0)
    hooks("transform_kanban_worker_launch", lambda **_: {"argv": ["/bin/sh", "-c", "true"]})
    hooks("transform_kanban_worker_launch", lambda **_: {"env": {"PATH": 1}})
    assert kbd._transform_worker_launch(_task(), None, cmd, env, None) == (cmd, env)


def test_the_dispatcher_launches_with_the_amended_argv(kanban_home, hooks, monkeypatch):
    import subprocess
    from unittest.mock import patch

    launched = []

    class _Proc:
        pid = 4242

    hooks("transform_kanban_worker_launch", lambda argv, **_: {"argv": [argv[0], "-P", *argv[1:]]})
    monkeypatch.setattr("hermes_cli.kanban_worker_preflight.refuse_unresolved_model", lambda *a, **k: None)
    conn = kbc.connect()
    try:
        tid = kb.create_task(conn, title="t", assignee="default")
        claimed = kb.claim_task(conn, tid)
        with patch.object(subprocess, "Popen", side_effect=lambda argv, **kw: launched.append(argv) or _Proc()):
            kbd._default_spawn(claimed, str(kanban_home))
    finally:
        conn.close()
    assert launched and "-P" in launched[0] and launched[0][-2:] == ["-m", "hermes_cli.kanban_worker_client"]
