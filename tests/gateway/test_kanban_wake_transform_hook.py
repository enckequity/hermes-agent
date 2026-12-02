"""Tests for the ``transform_kanban_wake`` hook: a plugin picks which wake kinds reach the status line and
appends text before the guidance. Without a callback, or with a broken one, the wake is unchanged."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from gateway import kanban_watchers_notifier as kwn
from hermes_cli.plugins import get_plugin_manager


@pytest.fixture
def hooks():
    mgr = get_plugin_manager()
    saved = {k: list(v) for k, v in mgr._hooks.items()}

    def add(name, fn):
        mgr._hooks.setdefault(name, []).append(fn)
    try:
        yield add
    finally:
        mgr._hooks = saved


def _wake(kinds):
    sub = {"task_id": "t_1", "platform": "relay", "chat_id": "c1", "delivery_mode": "wake"}
    d = {"sub": sub, "task": SimpleNamespace(title="A task", assignee="default", session_id=""),
         "events": [SimpleNamespace(kind=k, payload={}) for k in kinds], "board": None}
    n = kwn._KanbanNotification(None, d, platform_cls=None, sub_fail_counts={})
    n.build_wake_text()
    return n


def test_a_give_up_wake_can_drop_the_retry_label_and_add_a_line(hooks):
    def tidy(wake_kinds, status_kinds, **_):
        if "gave_up" not in wake_kinds:
            return None
        return {"status_kinds": [k for k in status_kinds if k not in ("crashed", "timed_out")],
                "append": "Tell the person once that it stopped."}

    hooks("transform_kanban_wake", tidy)
    both = _wake(["crashed", "gave_up"])
    assert "will retry" not in both.synth and "Tell the person once that it stopped." in both.synth
    assert both.synth.index("Tell the person once") < both.synth.rindex("\n\n")  # before the guidance
    assert both.wake_kinds == {"crashed", "gave_up"}  # delivery and diagnostics still see every kind
    crash = _wake(["crashed"])
    assert "will retry" in crash.synth and "Tell the person" not in crash.synth


def test_without_a_hook_or_with_a_bad_answer_the_wake_is_unchanged(hooks):
    stock = _wake(["crashed", "gave_up"]).synth
    hooks("transform_kanban_wake", lambda **_: 1 / 0)
    hooks("transform_kanban_wake", lambda **_: {"status_kinds": ["completed"]})  # not a subset of wake_kinds
    hooks("transform_kanban_wake", lambda **_: {"append": 3})
    assert _wake(["crashed", "gave_up"]).synth == stock
