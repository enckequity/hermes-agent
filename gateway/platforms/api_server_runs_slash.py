"""Native revision-fenced /compress on the legacy Runs route until the HTTP session API supports it (#7509)."""
import asyncio
import logging
from contextlib import suppress
from typing import Any, Optional

logger = logging.getLogger(__name__)

_COMPRESS_FAILED = "I couldn't compress this chat right now. Starting a new chat works just as well."


def slash_command(user_message: Any) -> Optional[str]:
    """Arguments for single-line /compress or its native alias; other inputs go to the normal turn."""
    if not isinstance(user_message, str):
        return None
    text = user_message.strip()
    if not text.startswith('/') or '\n' in text or len(text) > 500:
        return None
    name, _, args = text[1:].partition(' ')
    if not name:
        return None
    from hermes_cli.commands import resolve_command
    cmd = resolve_command(name)
    return args.strip() if cmd is not None and cmd.name == 'compress' else None


def _compress_notice(result: Any) -> str:
    status = result.get('status')
    if status == 'preview':
        return '\n'.join(result['lines'])
    if status != 'noop' and (result.get('operation') != 'compress' or status not in (None, 'applied', 'compressed', 'ok')):
        return _COMPRESS_FAILED
    summary = result.get('summary') or {}
    report = '\n'.join(filter(None, (summary.get('headline'), summary.get('token_line'), summary.get('note'))))
    if report:
        return report
    if status == 'noop':
        return "There's nothing to compress in this chat yet."
    return "Done. I compressed this chat; I still have the important parts."


async def _compress(adapter, session_id: str, args: str, run_id: str) -> str:
    from gateway.session_authorities import require_active_authority
    from gateway.session_contract import SessionActor, SessionRef
    from gateway.session_mutations import mutate_session
    from hermes_cli.gateway_mutations import slash_mutation

    try:
        authority = require_active_authority(adapter.gateway_runner, adapter._ensure_store)
        operation, payload = slash_mutation('/compress', args)
        ref = SessionRef(authority.profile_id, session_id)
        actor = SessionActor('api', authority.profile_id, frozenset({'session:read', 'session:control'}),
                             'api-run:' + run_id)
        snapshot = await authority.attach(actor, ref, history=False)
    except Exception as exc:
        if isinstance(exc, KeyError) or getattr(exc, 'reason', None) == 'not_found':
            # A fresh run_id session (no history yet) or an unknown id has nothing to compress.
            return "There's nothing to compress in this chat yet."
        logger.warning('[api_server] /compress on %s: attach refused: %s', session_id, getattr(exc, 'reason', exc))
        return _COMPRESS_FAILED
    try:
        handle = snapshot.handle
        result = await mutate_session(authority, actor, ref, {
            'session_id': ref.session_id, 'request_id': f'runs-compress:{run_id}',
            'expected_revision': handle.revision, 'expected_generation': handle.execution_generation,
            'operation': operation, 'payload': payload})
        return _compress_notice(result)
    except Exception as exc:
        logger.warning('[api_server] /compress on %s refused: %s', session_id, getattr(exc, 'reason', exc))
        return _COMPRESS_FAILED
    finally:
        with suppress(Exception):
            await authority.detach(actor, snapshot.subscription_id)


async def execute_slash_run(adapter, launch, args: str, *, run_event, retire) -> None:
    """Complete *launch* with the command's notice; the same terminal shape as ``_execute_run``."""
    run_id, loop = launch.run_id, asyncio.get_running_loop()
    try:
        adapter._set_run_status(run_id, 'running')
        with adapter._profile_scope(launch.request_profile):
            output = await _compress(adapter, launch.session_id, args, run_id)
        adapter._set_run_status(run_id, 'completed', output=output, last_event='run.completed')
        with suppress(Exception):
            loop.call_soon(launch.put_event, run_event(run_id, 'run.completed', output=output))
    except asyncio.CancelledError:
        adapter._set_run_status(run_id, 'cancelled', last_event='run.cancelled')
        with suppress(Exception):
            loop.call_soon(launch.put_event, run_event(run_id, 'run.cancelled'))
        raise
    except Exception as exc:
        logger.exception('[api_server] slash run %s failed', run_id)
        adapter._set_run_status(run_id, 'failed', error=str(exc), last_event='run.failed')
        with suppress(Exception):
            loop.call_soon(launch.put_event, run_event(run_id, 'run.failed', error=str(exc)))
    finally:
        with suppress(Exception):
            loop.call_soon(launch.put_event, None)
        retire(adapter, run_id)
