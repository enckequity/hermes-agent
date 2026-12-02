"""/v1/runs answers a single-line /compress (or /compact) with the session's native compress mutation, never a model turn."""
import asyncio
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import mock

from gateway.platforms import api_server_runs_slash as slash


class _Launch:
    def __init__(self):
        self.run_id, self.session_id, self.events = "run_1", "sess_1", []
        self.request_profile = "default"

    def put_event(self, event):
        self.events.append(event)


class _Adapter:
    def __init__(self, authority):
        self.gateway_runner = SimpleNamespace(session_authority=authority)
        self.statuses = []

    def _ensure_store(self):
        return self.gateway_runner.session_authority.persistence

    def _profile_scope(self, name):
        assert name == "default"
        return nullcontext()

    def _set_run_status(self, run_id, status, **fields):
        self.statuses.append((status, fields))


class _Authority:
    profile_id = "default"
    persistence = object()

    def __init__(self, attach_error=None):
        self.attach_error, self.detached = attach_error, False

    async def attach(self, actor, ref, *, history=True):
        if self.attach_error:
            raise self.attach_error
        return SimpleNamespace(subscription_id="sub", handle=SimpleNamespace(revision=7, execution_generation=3))

    async def detach(self, actor, subscription_id):
        self.detached = True

def _run(adapter, args=""):
    launch, retired = _Launch(), []

    async def go():
        await slash.execute_slash_run(adapter, launch, args,
                                      run_event=lambda rid, name, **f: {"event": name, **f},
                                      retire=lambda a, rid: retired.append(rid))
        await asyncio.sleep(0)
    asyncio.run(go())
    return launch, retired


class RunsSlashTest(unittest.TestCase):
    def test_only_single_line_known_commands_are_intercepted(self):
        self.assertEqual(slash.slash_command("/compress"), "")
        self.assertEqual(slash.slash_command("  /compress here 4 "), "here 4")
        self.assertEqual(slash.slash_command("/compact"), "")
        # Commands whose arguments are a request, and everyday words, stay a model turn.
        for text in ("/approvals", "/approvals off", "/new", "/reset", "compress please", "/compress\nand more", "/not-a-real-command", "/", "/ hi",
                     "/usr/local/bin is a path", None, ["/compress"], "/plan draft the invoice email",
                     "/bg send the report", "/help I can't log in", "/status", "/stop", "/new project",
                     "/queue call Sam", "/goal finish taxes"):
            self.assertIsNone(slash.slash_command(text), text)

    def test_compress_runs_the_native_mutation_on_the_run_session(self):
        authority = _Authority()
        adapter = _Adapter(authority)
        calls = []

        async def fake_mutate(auth, actor, ref, params):
            calls.append((actor, ref, params))
            return {"session_id": ref.session_id, "operation": "compress"}
        with mock.patch("gateway.session_mutations.mutate_session", fake_mutate):
            launch, retired = _run(adapter, "focus on billing")
        self.assertEqual(len(calls), 1)
        actor, ref, params = calls[0]
        self.assertEqual(ref.session_id, "sess_1")
        self.assertEqual(params["operation"], "compress")
        self.assertEqual(params["payload"], {"focus": "focus on billing"})
        self.assertEqual((params["expected_revision"], params["expected_generation"]), (7, 3))
        self.assertIn("session:control", actor.capabilities)
        self.assertTrue(authority.detached)
        status, fields = adapter.statuses[-1]
        self.assertEqual(status, "completed")
        self.assertIn("compressed this chat", fields["output"])
        self.assertEqual(launch.events[-1], None)
        self.assertEqual(launch.events[-2]["event"], "run.completed")
        self.assertEqual(retired, ["run_1"])

    def test_preview_preserves_native_options_and_report(self):
        adapter = _Adapter(_Authority())
        report = ["Preview: 8 messages", "Keeping the last 2 exchanges"]

        async def preview(authority, actor, ref, params):
            self.assertEqual(params["payload"], {"preview": True, "partial": True, "keep_last": 2})
            self.assertEqual(params["request_id"], "runs-compress:run_1")
            return {"status": "preview", "lines": report}

        with mock.patch("gateway.session_mutations.mutate_session", preview):
            _run(adapter, "here 2 --preview")
        self.assertEqual(adapter.statuses[-1][1]["output"], "\n".join(report))

    def test_wrong_store_and_unsupported_options_never_reach_mutation(self):
        adapter = _Adapter(_Authority())
        with mock.patch("gateway.session_mutations.mutate_session", side_effect=AssertionError("no mutation")) as mutate:
            with mock.patch.object(adapter, "_ensure_store", return_value=object()):
                _run(adapter, "--preview")
            self.assertIn("couldn't compress", adapter.statuses[-1][1]["output"])
            _run(adapter, "--aggressive")
            self.assertIn("couldn't compress", adapter.statuses[-1][1]["output"])
            mutate.assert_not_called()

    def test_reports_native_compression_results(self):
        summary = {"headline": "Compression refused", "note": "No messages changed."}
        self.assertEqual(slash._compress_notice({"status": "noop", "summary": summary}),
                         "Compression refused\nNo messages changed.")
        self.assertEqual(slash._compress_notice({}), slash._COMPRESS_FAILED)

    def test_noop_and_refusal_answer_plainly(self):
        adapter = _Adapter(_Authority())

        async def noop(*a):
            return {"status": "noop"}

        async def refused(*a):
            raise RuntimeError("session_busy")
        with mock.patch("gateway.session_mutations.mutate_session", noop):
            _run(adapter)
        self.assertIn("nothing to compress", adapter.statuses[-1][1]["output"])
        with mock.patch("gateway.session_mutations.mutate_session", refused):
            _run(adapter)
        self.assertEqual(adapter.statuses[-1][0], "completed")
        self.assertIn("couldn't compress", adapter.statuses[-1][1]["output"])

    def test_fresh_session_and_no_authority(self):
        adapter = _Adapter(_Authority(attach_error=KeyError("sess_1")))
        _run(adapter)
        self.assertIn("nothing to compress", adapter.statuses[-1][1]["output"])
        adapter = _Adapter(_Authority(attach_error=PermissionError("permission_denied")))
        _run(adapter)
        self.assertIn("couldn't compress", adapter.statuses[-1][1]["output"])
        adapter = _Adapter(None)
        _run(adapter)
        self.assertEqual(adapter.statuses[-1][0], "completed")

    def test_runs_door_answers_slash_before_any_model_admission(self):
        import inspect
        from gateway.platforms import api_server_runs
        runs = inspect.getsource(api_server_runs)
        hook = runs.index("args = slash_command(user_message)")
        self.assertLess(hook, runs.index("admitted = await self._admit_to_live_bot_chat("))
        self.assertLess(hook, runs.index("refused = await _admit_run_to_authority("))


if __name__ == "__main__":
    unittest.main()