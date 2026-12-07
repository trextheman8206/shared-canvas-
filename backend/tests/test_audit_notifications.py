import asyncio
import json
import sys
import time
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "control_mesh"))  # so it runs on its own, not only after test_remote_users
from test_remote_users import host_client, user_client, next_where  # noqa: E402
from backend.notices import Notices  # noqa: E402


def test_notification_survives_restart_and_only_its_device_can_ack(tmp_path):
    path = tmp_path/'notices.json'
    queued = Notices(path).add('host', 'phone-a', 'Done', 'The checks have finished')
    reopened = Notices(path)
    assert reopened.pending('phone-a')[0]['id'] == queued['id']
    assert not reopened.acknowledge('phone-b', queued['id'], 'posted')
    assert reopened.acknowledge('phone-a', queued['id'], 'blocked')
    assert reopened.pending('phone-a')[0]['state'] == 'blocked'
    assert reopened.acknowledge('phone-a', queued['id'], 'posted')
    assert Notices(path).pending('phone-a') == []
    assert Notices(path).describe('other') == []


def test_notification_history_is_bounded(tmp_path):
    notices = Notices(tmp_path/'notices.json')
    for i in range(205): notices.add('host', 'p', 'Update', str(i))
    assert len(notices.items) == 200 and len(notices.pending('p')) == 20
    first = next(iter(notices.items.values()))
    first['created'] = time.time()-8*86400
    notices.add('host','p','Latest','Ready')
    assert first['id'] not in notices.items


def test_notification_owner_boundary_queue_and_real_phone_receipt(stack):
    control, base, ws_base = stack
    host = host_client(base)
    user, user_id = user_client(control, base, 'notice-user')
    def pair(owner, name):
        device_id, token = control.device_book.pair(control.device_book.new_code(owner), name)
        return {'device_id':device_id,'token':token}
    own, other = pair('host','Notice QA phone'), pair(user_id,'Other phone')
    assert user.post('/api/devices/notify',json={'device_id':own['device_id'],'text':'bad'}).status_code == 403
    assert host.post('/api/devices/notify',json={'device_id':other['device_id'],'text':'bad'}).status_code == 409
    entry = host.post('/api/devices/notify',json={'device_id':own['device_id'],'text':'QA complete'}).json()['notifications'][0]
    assert entry['state'] == 'queued'
    async def run():
        async with websockets.connect(ws_base+'/ws/device',additional_headers={'Authorization':'Bearer '+own['token']}) as ws:
            await ws.send(json.dumps({'type':'status','info':{'os':'Android','notifications':True}}))
            m = await next_where(ws, lambda m:m.get('type')=='notice')
            assert m['id'] == entry['id'] and m['text'] == 'QA complete'
            await ws.send(json.dumps({'type':'notice_ack','id':m['id'],'state':'posted'}))
            for _ in range(30):
                await asyncio.sleep(.02)
                state = await asyncio.to_thread(lambda:host.get('/api/device-notifications').json()['notifications'])
                if any(v['id']==entry['id'] and v['state']=='posted' for v in state): return
            raise AssertionError('Phone receipt was not saved')
    asyncio.run(run())
