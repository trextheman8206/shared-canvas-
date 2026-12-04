import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import localai
from app.models_discovery import discover
from app.studio import ModelShop


async def quiet(*args): pass


def test_explicit_model_rescan_finds_a_new_file_inside_the_cache_window(tmp_path, monkeypatch):
    monkeypatch.setenv("CW_ONLY_APP_MODELS", "1")
    library = localai.Library(tmp_path)
    library.dir.mkdir()
    runner = SimpleNamespace(library=library, state="idle")
    provider = SimpleNamespace(cfg={"discovery": "local"}, kind="local", runner=runner)
    gateway = SimpleNamespace(providers={"local": provider})
    assert asyncio.run(discover(gateway))[0]["models"] == []
    (library.dir / "New.gguf").write_bytes(b"fixture")
    assert asyncio.run(discover(gateway))[0]["models"] == []
    found = asyncio.run(discover(gateway, refresh=True))[0]["models"]
    assert [model["id"] for model in found] == ["New.gguf"]


@pytest.mark.parametrize('status,content', [(200,b'short'),(416,b'')])
def test_incomplete_download_is_not_promoted(tmp_path, monkeypatch, status, content):
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(lambda r:httpx.Response(status,content=content))))
    target=tmp_path/'model.gguf'
    target.with_suffix('.gguf.part').write_bytes(b'partial')
    with pytest.raises(RuntimeError):
        asyncio.run(localai.fetch_file('https://example.test/model',target,None,100,quiet))
    assert not target.exists()


def test_split_library_requires_and_counts_every_shard(tmp_path, monkeypatch):
    monkeypatch.setenv('CW_ONLY_APP_MODELS','1')
    folder=tmp_path/'models/acme'
    folder.mkdir(parents=True)
    (folder/'M-00001-of-00002.gguf').write_bytes(b'a'*1000)
    library=localai.Library(tmp_path)
    assert library.scan() == []
    (folder/'M-00002-of-00002.gguf').write_bytes(b'b'*1000)
    library.forget()
    monkeypatch.setattr(localai,'MINI_MAX_BYTES',1500)
    model,=library.scan()
    assert model['size']==2000 and not model['mini']


def test_small_model_can_be_the_main_model(tmp_path, monkeypatch):
    monkeypatch.setenv('CW_ONLY_APP_MODELS','1')
    path=tmp_path/'models/acme/Tiny.gguf'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'x'*10)
    library=localai.Library(tmp_path)
    runner=localai.Runner(tmp_path,localai.Runtime(tmp_path),library)
    assert runner.default_model()['id']=='acme/Tiny.gguf'


def test_partial_media_folder_is_never_selectable(tmp_path):
    (tmp_path/'image/incomplete.part').mkdir(parents=True)
    shop=ModelShop(tmp_path,None,None)
    assert shop.installed()==[]
    with pytest.raises(ValueError): shop.choose('image','incomplete.part')


def test_media_resume_verifies_available_hash(tmp_path):
    good,bad=b'goodweight',b'bad-weight'
    output=tmp_path/'partial/unet/weights.safetensors'
    output.parent.mkdir(parents=True)
    output.write_bytes(bad)
    file={'path':'unet/weights.safetensors','size':len(good),'lfs':{'size':len(good),'oid':hashlib.sha256(good).hexdigest()}}
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r:httpx.Response(200,content=good))) as client:
            await ModelShop(tmp_path/'media',None,None)._fetch_file(client,{'repo':'acme/M','done':0},file,tmp_path/'partial')
    asyncio.run(run())
    assert output.read_bytes()==good


def test_huggingface_tree_follows_next_page(tmp_path,monkeypatch):
    calls=[]
    def handler(request):
        calls.append(str(request.url))
        if 'cursor' in request.url.params:
            return httpx.Response(200,json=[{'type':'file','path':'second.gguf','size':20}])
        return httpx.Response(200,json=[{'type':'file','path':'first.gguf','size':10}],headers={'Link':'<https://huggingface.co/api/models/acme/M/tree/main?cursor=next>; rel="next"'})
    real=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(localai,'nvidia_info',lambda:None)
    files=asyncio.run(localai.Downloads(localai.Library(tmp_path)).files('acme/M'))
    assert {f['file'] for f in files}=={'first.gguf','second.gguf'} and len(calls)==2


def test_existing_bad_model_is_verified_before_download_reports_done(tmp_path, monkeypatch):
    target = tmp_path/'models/acme/M/model.gguf'
    target.parent.mkdir(parents=True)
    target.write_bytes(b'bad!')
    good = b'good'
    async def fetch(url, dest, sha, size, progress, headers):
        dest.write_bytes(good)
    monkeypatch.setattr(localai, 'fetch_file', fetch)
    downloads = localai.Downloads(localai.Library(tmp_path))
    downloads.items['qa'] = {'total':4}
    asyncio.run(downloads._run('qa','acme/M',[{'file':'model.gguf','size':4,'sha256':hashlib.sha256(good).hexdigest()}]))
    assert target.read_bytes() == good and downloads.items['qa']['state'] == 'done'


def test_tuned_model_leaves_headroom_and_respects_manual_choices():
    model = {'size': 3650 * 1048576}
    tuned = {'memory': 'fast_ssd', 'prefer_full_gpu': True}
    assert localai.fit_options(tuned, model, 16384, 5600)['gpu_layers'] == 99
    assert localai.fit_options(tuned, model, 16384, 5000) == tuned
    assert localai.fit_options(tuned, model, 32768, 5600) == tuned
    manual = {**tuned, 'gpu_layers': 0}
    assert localai.fit_options(manual, model, 16384, 5600) == manual
