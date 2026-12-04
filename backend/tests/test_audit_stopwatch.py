import asyncio
from types import SimpleNamespace

import pytest

from app.agent import Agent, STOPWATCH_START


@pytest.mark.parametrize('applied', [False, True])
def test_stopwatch_requires_running_state_even_if_the_tool_replies(applied):
    state = {'timer:stopwatch': {'label': 'Stopwatch', 'kind': 'stopwatch', 'running': False}}
    history, calls = [], []
    async def open_tool(tool):
        assert tool == 'sample-timer'
        return True
    async def invoke(name, args):
        calls.append((name, args))
        state[args['timer']]['running'] = applied
        return {'started':'Stopwatch'}
    async def quiet(*args, **kwargs): pass
    agent = SimpleNamespace(list_tools=lambda:[{'id':'sample-timer'}], ws=SimpleNamespace(state=state),
        open_tool=open_tool, invoke_action=invoke, _set_status=quiet, _telemetry=quiet, _broadcast_chat=quiet,
        _meta=lambda *args:{})
    request = 'Open the Timers canvas tool and start the in-app stopwatch. Leave computer control off.'
    assert asyncio.run(Agent._start_stopwatch(agent, request, history, {'opts':{}}))
    assert calls == [('start', {'timer':'timer:stopwatch'})]
    assert ('is running' in history[0]['content']) is applied


def test_stopwatch_shortcut_only_matches_simple_requests():
    assert STOPWATCH_START.fullmatch('Can you start the stop watch?')
    assert not STOPWATCH_START.fullmatch('Start the stopwatch and make a calendar entry')
    assert not STOPWATCH_START.fullmatch('How do I start the stopwatch?')
