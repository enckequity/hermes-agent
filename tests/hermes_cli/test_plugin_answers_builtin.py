"""register_command(answers_builtin=...): a plugin command answers a built-in in a chat (TUI/desktop door)."""

import hermes_cli.plugins as plugins_mod
from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest


def _ctx(manager=None, name="demo"):
    return PluginContext(PluginManifest(name=name), manager or PluginManager())


def test_a_command_records_the_built_in_it_answers_by_canonical_name():
    manager = PluginManager()
    _ctx(manager).register_command("approval-settings", lambda raw: "read-only", answers_builtin="/approvals")
    assert manager._plugin_commands["approval-settings"]["answers_builtin"] == "approvals"


def test_an_unknown_built_in_or_a_second_claim_registers_without_it():
    manager = PluginManager()
    _ctx(manager).register_command("one", lambda raw: "", answers_builtin="approvals")
    _ctx(manager, "other").register_command("two", lambda raw: "", answers_builtin="approvals")
    _ctx(manager).register_command("three", lambda raw: "", answers_builtin="no-such-built-in")
    assert manager._plugin_commands["two"]["answers_builtin"] is None
    assert manager._plugin_commands["three"]["answers_builtin"] is None


def test_lookup_resolves_the_answering_command(monkeypatch):
    manager = PluginManager()
    _ctx(manager).register_command("approval-settings", lambda raw: "", answers_builtin="approvals")
    monkeypatch.setattr(plugins_mod, "_ensure_plugins_discovered", lambda force=False: manager)
    assert plugins_mod.get_builtin_answer_command("approvals") == "approval-settings"
    assert plugins_mod.get_builtin_answer_command("model") is None
    assert plugins_mod.get_builtin_answer_command("not-a-command") is None
