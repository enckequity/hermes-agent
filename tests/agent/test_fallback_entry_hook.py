"""The post-request hook identifies a configured fallback only after it supplied the reply."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from openai import OpenAI

from agent.turn_api_call import perform_api_call
from agent.turn_response_intake import _fire_post_api_request_hook
from tests.agent.test_provider_fallback import _make_agent


@pytest.fixture
def route(monkeypatch):
    credential = "synthetic-fixture-key"
    calls = []

    def transport(request):
        assert request.headers["authorization"] == f"Bearer {credential}"
        calls.append(request)
        if json.loads(request.content).get("stream"):
            def chunk(delta, finish):
                return {"id": "fixture", "object": "chat.completion.chunk", "created": 1, "model": "test-model",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            chunks = [chunk({"role": "assistant", "content": "ready"}, None), chunk({}, "stop")]
            wire = "".join(f"data: {json.dumps(frame)}\n\n" for frame in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=wire)
        return httpx.Response(200, json={
            "id": "fixture", "object": "chat.completion", "created": 1, "model": "test-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ready"}, "finish_reason": "stop"}],
        })

    client = OpenAI(api_key=credential, base_url="https://fixture.invalid/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(transport)))
    monkeypatch.setenv("FALLBACK_FIXTURE_KEY", credential)
    agent = _make_agent({"provider": "openai", "model": "test-model", "key_env": "FALLBACK_FIXTURE_KEY"})
    agent._current_api_request_id = "turn:api:1"
    with patch("agent.auxiliary_client.resolve_provider_client", return_value=(client, "test-model")):
        assert agent._try_activate_fallback()
    agent._disable_streaming = True
    monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
    monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
    yield agent, calls
    client.close()


def run(agent, kwargs=None):
    kwargs = {"model": agent.model, "messages": [{"role": "user", "content": "fixture"}], **(kwargs or {})}
    return perform_api_call(agent, api_kwargs=kwargs, _original_api_kwargs=kwargs, _llm_middleware_trace=[],
                            _moa_prepared_request=None, _retry=None, thinking_spinner=None, retry_count=0,
                            api_call_count=2, api_request_id="turn:api:2", effective_task_id="task", turn_id="turn",
                            interrupted=False)


@pytest.mark.parametrize("stream", [False, True])
def test_hook_identifies_bound_entry_only_for_dispatched_reply(route, monkeypatch, stream):
    agent, calls = route
    monkeypatch.setattr("agent.turn_api_call._should_stream", lambda _: stream)
    verdict = run(agent)
    assert len(calls) == 1
    event = {}
    with (patch("hermes_cli.lifecycle.has_hook", return_value=True),
          patch("hermes_cli.lifecycle.invoke_hook", side_effect=lambda name, **fields: event.update(fields))):
        message = verdict.response.choices[0].message
        _fire_post_api_request_hook(agent, verdict.response, message, "stop", api_messages=[], api_call_count=2,
                                   api_duration=0, api_start_time=0, api_request_id="turn:api:2",
                                   effective_task_id="task", turn_id="turn", fallback_entry=verdict.fallback_entry)
    assert event["fallback_entry"] == {"chain_index": 0, "trigger_request_id": "turn:api:1"}


def test_normal_turn_forwards_only_the_receipt_for_the_response_that_ran(route):
    import hermes_time
    from tests.agent.test_first_chunk_at_hook import _run_with_hooks

    agent, calls = route
    agent._rate_limited_until = hermes_time.deadline_clock() + 300
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent.compression_enabled = False
    agent.save_trajectories = False
    result, post = _run_with_hooks(agent)
    assert result["final_response"] == "ready"
    assert len(calls) == len(post) == 1
    assert post[0]["fallback_entry"] == {"chain_index": 0, "trigger_request_id": "turn:api:1"}


@pytest.fixture
def plugin(monkeypatch):
    from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
    from hermes_constants import hermes_home_key

    manager = PluginManager(scope_key=hermes_home_key())
    manifest = PluginManifest(name="fixture", version="0.0.1", kind="backend")
    monkeypatch.setattr("hermes_cli.plugins._delivery_manager", lambda: manager)
    return PluginContext(manifest=manifest, manager=manager)


@pytest.mark.parametrize("replacement", ["skip", "replace", "mutate", "repeat"])
def test_middleware_replacement_does_not_inherit_fallback(route, plugin, replacement):
    agent, calls = route

    def middleware(request, next_call):
        if replacement == "skip":
            return object()
        provider_reply = next_call(request)
        if replacement == "mutate":
            provider_reply.choices[0].message.content = "replacement"
            return provider_reply
        if replacement == "repeat":
            with pytest.raises(RuntimeError, match="more than once"):
                next_call({**request, "model": "another-model"})
            return provider_reply
        return object()

    plugin.register_middleware("llm_execution", middleware)
    assert run(agent).fallback_entry is None
    assert len(calls) == (replacement != "skip")


@pytest.mark.parametrize("content", ["fixture", [{"text": "structured"}]])
def test_fixed_signature_post_hook_still_observes_unattributed_content(route, plugin, content):
    agent, _ = route
    verdict = run(agent)
    received = []
    seen = []
    plugin.register_hook("post_api_request", lambda api_request_id: received.append(api_request_id))
    plugin.register_hook("post_api_request", lambda **payload: seen.append(payload))
    message = verdict.response.choices[0].message.model_copy(update={"content": content})
    _fire_post_api_request_hook(agent, verdict.response, message, "stop", api_messages=[], api_call_count=2,
                               api_duration=0, api_start_time=0, api_request_id="turn:api:2",
                               effective_task_id="task", turn_id="turn",
                               fallback_entry=verdict.fallback_entry if isinstance(content, list) else None)
    assert received == ["turn:api:2"]
    assert "fallback_entry" not in seen[0]


@pytest.mark.parametrize("condition", ["implicit", "rotated", "restored", "entry", "model", "relay", "header"])
def test_unverifiable_binding_does_not_claim_credential(route, monkeypatch, condition):
    agent, _ = route
    kwargs = {}
    if condition == "implicit":
        agent._explicit_route_api_key = None
    elif condition == "rotated":
        agent.api_key = "a-different-fixture-key"
    elif condition == "restored":
        from agent.route_verdicts import reset_route_verdicts
        reset_route_verdicts(agent)
    elif condition == "entry":
        agent._explicit_route_entry = dict(agent._explicit_route_entry)
    elif condition == "model":
        kwargs["model"] = "another-model"
    elif condition == "relay":
        # A live managed host may substitute a reply; the transport itself stays synthetic here.
        host = SimpleNamespace(managed_execution_enabled=lambda: True)
        monkeypatch.setattr("agent.relay_runtime.get_runtime", lambda **_: host)
        monkeypatch.setattr("agent.relay_llm._ManagedAttempt.resolve", lambda *args, **kwargs: None)
    elif condition == "header":
        kwargs["extra_headers"] = {"x-api-key": "other-fixture"}
    assert run(agent, kwargs).fallback_entry is None
