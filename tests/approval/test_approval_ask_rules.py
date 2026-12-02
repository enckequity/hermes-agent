"""Tests for user-defined ask rules (approvals.ask in config.yaml).

approvals.ask uses the same fnmatch globs as approvals.deny, but a match is one more
dangerous-command finding: it prompts (or the smart reviewer judges it) instead of blocking.
"""

import argparse

import pytest

from approval import context as approval_context
from approval import floors as approval_floors
from approval import gate as mod
from hermes_cli import approvals_test as at


@pytest.fixture
def ask_config(monkeypatch):
    state = {"config": {"mode": "manual", "ask": []}}

    def set_ask(patterns, **extra):
        state["config"] = {"mode": "manual", "ask": list(patterns), **extra}

    monkeypatch.setattr(approval_context, "_get_approval_config", lambda: state["config"])
    return set_ask


def test_no_rules_is_noop(ask_config):
    ask_config([])
    assert approval_floors._match_user_ask_rule("rm notes.txt") is None
    assert mod._command_findings("rm notes.txt") == []


def test_plain_delete_becomes_a_finding(ask_config):
    ask_config(["rm *"])
    assert approval_floors._match_user_ask_rule("rm notes.txt") == "rm *"
    assert mod._command_findings("rm notes.txt") == [("approvals.ask:rm *", "matches approvals.ask rule 'rm *'")]


def test_quote_obfuscation_still_matches(ask_config):
    ask_config(["rm *"])
    assert approval_floors._match_user_ask_rule("r''m notes.txt") == "rm *"


def test_ask_rule_never_blocks(ask_config):
    ask_config(["rm *"])
    assert approval_floors._match_user_deny_rule("rm notes.txt") is None


def test_builtin_pattern_keeps_its_own_key(ask_config):
    ask_config(["rm *"])
    key, _ = mod._command_findings("rm -rf build/")[0]
    assert key != "approvals.ask:rm *"


def test_unmatched_command_stays_clean(ask_config):
    ask_config(["rm *", "gh repo delete*"])
    assert mod._command_findings("ls -la") == []


def test_dry_run_reports_ask(ask_config, monkeypatch, capsys):
    ask_config(["gh repo delete*"])
    monkeypatch.setattr(mod, "_YOLO_MODE_FROZEN", False)
    monkeypatch.setattr(mod, "is_current_session_yolo_enabled", lambda: False)
    monkeypatch.setattr(mod, "load_permanent_allowlist", lambda: set())
    rc = at.approvals_test_command(argparse.Namespace(command_words=["gh", "repo", "delete", "o/r", "--yes"],
                                                      env_type="local", json=False))
    out = capsys.readouterr().out
    assert rc == 2 and "ask-approval" in out and "approvals.ask rule 'gh repo delete*'" in out
