"""A worker that completes its own task keeps a working directory after its
scratch dir is removed: completion runs inside the worker, which still has the
rest of its turn to answer."""
import os
import tempfile
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACES_ROOT", raising=False)
    here = os.getcwd()
    yield tmp_path
    os.chdir(here)


def _scratch_task(conn):
    tid = kb.create_task(conn, title="own card")
    wp = kb.workspaces_root() / tid
    wp.mkdir(parents=True)
    (wp / "draft.txt").write_text("work", encoding="utf-8")
    with kb.write_txn(conn):
        conn.execute(
            "UPDATE tasks SET status='ready', workspace_kind='scratch', workspace_path=? WHERE id=?",
            (str(wp), tid),
        )
    return tid, wp


def test_own_worker_moves_out_before_its_scratch_dir_is_removed(board, monkeypatch):
    with kbc.connect_closing() as conn:
        tid, wp = _scratch_task(conn)
        monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
        monkeypatch.setenv("TERMINAL_CWD", str(wp))
        os.chdir(wp)
        assert kb.complete_task(conn, tid, result="done")
    assert not wp.exists()
    cwd = os.getcwd()  # raised FileNotFoundError before the fix
    assert Path(cwd).resolve() == Path(tempfile.gettempdir()).resolve()
    assert os.environ["TERMINAL_CWD"] == tempfile.gettempdir()


def test_own_worker_in_a_subfolder_of_its_scratch_dir_moves_too(board, monkeypatch):
    with kbc.connect_closing() as conn:
        tid, wp = _scratch_task(conn)
        (wp / "src").mkdir()
        monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
        monkeypatch.setenv("TERMINAL_CWD", str(wp / "src"))
        os.chdir(wp / "src")
        assert kb.complete_task(conn, tid, result="done")
    assert not wp.exists()
    assert Path(os.getcwd()).resolve() == Path(tempfile.gettempdir()).resolve()
    assert os.environ["TERMINAL_CWD"] == tempfile.gettempdir()


def test_another_process_completing_the_task_keeps_its_cwd(board, monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with kbc.connect_closing() as conn:
        tid, wp = _scratch_task(conn)
        monkeypatch.setenv("HERMES_KANBAN_TASK", "t_someone_else")
        monkeypatch.setenv("TERMINAL_CWD", str(elsewhere))
        os.chdir(elsewhere)
        assert kb.complete_task(conn, tid, result="done")
    assert not wp.exists()
    assert Path(os.getcwd()).resolve() == elsewhere.resolve()
    assert os.environ["TERMINAL_CWD"] == str(elsewhere)


def test_own_worker_outside_its_scratch_dir_is_not_moved(board, monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with kbc.connect_closing() as conn:
        tid, wp = _scratch_task(conn)
        monkeypatch.setenv("HERMES_KANBAN_TASK", tid)
        monkeypatch.setenv("TERMINAL_CWD", str(elsewhere))
        os.chdir(elsewhere)
        assert kb.complete_task(conn, tid, result="done")
    assert not wp.exists()
    assert Path(os.getcwd()).resolve() == elsewhere.resolve()
    assert os.environ["TERMINAL_CWD"] == str(elsewhere)
