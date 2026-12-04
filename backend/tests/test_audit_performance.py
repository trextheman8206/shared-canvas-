import time
from pathlib import Path
from unittest.mock import Mock

from app.training import Trainer


async def nothing(*args): pass


def test_dataset_statistics_are_reused_until_files_change(tmp_path,monkeypatch):
    folder=tmp_path/'datasets'
    folder.mkdir()
    dataset=folder/'one.jsonl'
    dataset.write_text('{"text":"one"}\n','utf-8')
    trainer=Trainer(tmp_path,tmp_path/'models',lambda:None,nothing,nothing)
    describe=Mock(wraps=Trainer._describe_dataset)
    monkeypatch.setattr(trainer,'_describe_dataset',describe)
    assert trainer.local_datasets()[0]['rows']==1
    assert trainer.local_datasets()[0]['rows']==1
    assert describe.call_count==1
    with dataset.open('a',encoding='utf-8') as out:out.write('{"text":"two"}\n')
    assert trainer.local_datasets()[0]['rows']==2
    assert describe.call_count==2
