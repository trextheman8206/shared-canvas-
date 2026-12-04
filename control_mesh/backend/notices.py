"""Durable, bounded notifications for a device's own account, with receipt tracking."""
import json
import os
import time
import uuid
from pathlib import Path


class Notices:
    def __init__(self, path: Path):
        self.path = path
        try:
            self.items = json.loads(path.read_text('utf-8'))
            if not isinstance(self.items, dict):
                self.items = {}
        except (OSError, ValueError):
            self.items = {}

    def _save(self):
        cutoff = time.time() - 7 * 86400
        self.items = dict(list((k, v) for k, v in self.items.items() if v.get('created', 0) > cutoff)[-200:])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix('.tmp')
        temp.write_text(json.dumps(self.items, ensure_ascii=False), 'utf-8')
        os.replace(temp, self.path)

    def add(self, owner, device, title, text):
        entry = dict(id=uuid.uuid4().hex, owner=owner, device=device, title=title[:100], text=text[:2000],
                     created=time.time(), state='queued')
        self.items[entry['id']] = entry
        self._save()
        return dict(entry)

    def pending(self, device):
        cutoff = time.time() - 7 * 86400
        return [dict(v) for v in self.items.values() if v['device'] == device and v['created'] > cutoff
                and v['state'] in ('queued', 'blocked')][-20:]

    def acknowledge(self, device, notice_id, state):
        item = self.items.get(notice_id)
        if not item or item['device'] != device or state not in ('posted', 'blocked'):
            return False
        item.update(state=state, acknowledged=time.time())
        self._save()
        return True

    def describe(self, owner):
        return [dict(v) for v in self.items.values() if v['owner'] == owner]
