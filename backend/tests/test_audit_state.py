"""Regression checks for the approved audit's data-protection findings."""
from unittest.mock import Mock
from unittest.mock import AsyncMock
import asyncio

import pytest

from app.state import Workspace
from app.studio import ModelShop


def test_undo_refuses_the_whole_edit_when_any_element_changed():
    workspace = Workspace()
    workspace.adopt({}, {"note": {"text": "newer"}, "arrow": {"from": "note"}, "other": "untouched"})
    before = {"note": None, "arrow": None}
    after = {"note": {"text": "original"}, "arrow": {"from": "note"}}

    accepted, rejected = workspace.apply(before, "human", expected=after)
    assert accepted == {} and rejected.keys() == before.keys()
    assert workspace.state == {"note": {"text": "newer"}, "arrow": {"from": "note"}, "other": "untouched"}
    assert workspace.version == 1

    workspace.apply({"note": {"text": "original"}}, "human")
    assert workspace.apply(before, "human", expected=after) == (before, {})
    assert workspace.state == {"other": "untouched"}
    assert workspace.apply(after, "human", expected=before) == (after, {})


@pytest.mark.parametrize('name', ['.', '..', '../one', 'one/two', 'one\\two'])
def test_media_delete_cannot_escape_one_model(tmp_path, monkeypatch, name):
    (tmp_path / 'image' / 'one').mkdir(parents=True)
    remove = Mock()
    monkeypatch.setattr('app.studio.shutil.rmtree', remove)
    with pytest.raises(ValueError):
        ModelShop(tmp_path, None, None).delete('image', name)
    remove.assert_not_called()


def test_media_delete_preserves_sibling_models(tmp_path):
    for name in ['one', 'two']:
        (tmp_path / 'image' / name).mkdir(parents=True)
    ModelShop(tmp_path, None, None).delete('image', 'one')
    assert not (tmp_path / 'image' / 'one').exists()
    assert (tmp_path / 'image' / 'two').is_dir()


def edited_workspace():
    workspace = Workspace()
    workspace.load_tool({'id': 'probe'})
    workspace.adopt({}, {'card': {'title': 'human'}})
    workspace.apply({'card': {'title': 'edited'}}, 'human')
    return workspace


def test_failed_save_remains_pending_and_retries():
    workspace = edited_workspace()
    workspace.states = Mock()
    workspace.states.save.side_effect = [OSError('disk temporarily unavailable'), True]
    with pytest.raises(OSError):
        workspace.save()
    assert workspace.dirty
    workspace.save()
    assert workspace.states.save.call_count == 2
    assert not workspace.dirty


def test_storage_rejection_is_not_a_successful_save():
    workspace = edited_workspace()
    workspace.states = Mock()
    workspace.states.save.return_value = False
    with pytest.raises(OSError):
        workspace.save()
    assert workspace.dirty


def test_ai_action_cannot_overwrite_human_edit():
    workspace = edited_workspace()
    workspace.focus('card', True)
    accepted, rejected = workspace.apply({'card': None}, 'action')
    assert accepted == {} and 'card' in rejected
    assert workspace.state['card']['title'] == 'edited'


def test_rejected_action_repairs_the_originating_iframe(monkeypatch):
    from app import main
    workspace = edited_workspace()
    monkeypatch.setattr(main, 'workspace', workspace)
    monkeypatch.setattr(main.hub, 'send', AsyncMock())
    monkeypatch.setattr(main.hub, 'broadcast', AsyncMock())

    async def run():
        future = asyncio.get_running_loop().create_future()
        main.pending_actions['audit-call'] = future
        main.pending_action_clients['audit-call'] = 'audit-client'
        try:
            await main.handle('audit-client', {'type':'action_patch','call_id':'audit-call','patch':{'card':None}})
            repair = main.hub.send.call_args.args[1]
            assert repair['patch']['card']['title'] == 'edited' and repair['source'] == 'sync'
            await main.handle('audit-client', {'type':'action_result','call_id':'audit-call','ok':True,'result':{}})
            with pytest.raises(RuntimeError, match='editing'):
                await future
        finally:
            main.pending_actions.pop('audit-call', None)
            main.pending_action_clients.pop('audit-call', None)
    asyncio.run(run())
