import asyncio
from pathlib import Path

import httpx
import pytest

from app.gateway.router import ModelGateway
from app import models_discovery, localai
from app.studio import ModelShop


@pytest.mark.parametrize('text',['Add Write docs to doing','Add Explain setup to doing','Add Draft email to doing','move Write docs to done'])
def test_canvas_item_titles_do_not_trigger_heavy_planning(text):
    gateway=ModelGateway(Path(__file__).resolve().parents[1]/'config.json')
    assert gateway.classify(text)=='light'


def test_real_planning_request_stays_heavy():
    gateway=ModelGateway(Path(__file__).resolve().parents[1]/'config.json')
    assert gateway.classify('Write a design and explain the tradeoffs')=='heavy'


def test_gemini_catalogue_comes_from_provider(monkeypatch):
    monkeypatch.setenv('GEMINI_API_KEY','test-key')
    gateway=ModelGateway(Path(__file__).resolve().parents[1]/'config.json')
    provider=gateway.providers['gemini']
    real=httpx.AsyncClient
    def handler(request):
        assert request.headers.get('x-goog-api-key')=='test-key'
        return httpx.Response(200,json={'models':[{'name':'models/gemini-live-choice','supportedGenerationMethods':['generateContent']},
                                                {'name':'models/embedding-only','supportedGenerationMethods':['embedContent']}]})
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(handler)))
    group,=asyncio.run(models_discovery.discover(gateway,only='gemini'))
    assert [m['id'] for m in group['models']]==['gemini-live-choice']


def test_text_shop_excludes_known_non_chat_tasks(tmp_path,monkeypatch):
    real=httpx.AsyncClient
    entries=[{'id':'acme/chat','pipeline_tag':'text-generation'}, {'id':'acme/embeddings','pipeline_tag':'feature-extraction'},
             {'id':'acme/speech','pipeline_tag':'automatic-speech-recognition'}]
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kw:real(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=entries))))
    rows=asyncio.run(ModelShop(tmp_path,None,localai.Downloads(localai.Library(tmp_path))).search('','text'))
    assert [r['id'] for r in rows]==['acme/chat']
