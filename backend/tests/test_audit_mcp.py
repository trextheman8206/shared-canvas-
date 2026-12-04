from types import SimpleNamespace
from unittest.mock import Mock

from app import mcp_client
from app.settings import _clean_server


def test_mcp_preserves_quoted_windows_arguments():
    config=_clean_server({'name':'test','command':'python','args':r'--directory "C:\Users\Example\Shared Canvas" run server.py'})
    assert config['args']==['--directory',r'C:\Users\Example\Shared Canvas','run','server.py']


def test_mcp_reads_every_tools_page(monkeypatch):
    server=mcp_client.MCPServer({'name':'test','command':'python'})
    calls=[]
    def request(method,params,**kwargs):
        calls.append((method,params))
        if method=='initialize': return {}
        return {'tools':[{'name':'second'}]} if params.get('cursor') else {'tools':[{'name':'first'}],'nextCursor':'more'}
    monkeypatch.setattr(server,'request',request)
    monkeypatch.setattr(server,'notify',lambda *args:None)
    monkeypatch.setattr(mcp_client.subprocess,'Popen',lambda *a,**kw:SimpleNamespace())
    monkeypatch.setattr(mcp_client.threading,'Thread',lambda **kw:SimpleNamespace(start=lambda:None))
    server.start()
    assert [t['name'] for t in server.tools]==['first','second']
    assert ('tools/list',{'cursor':'more'}) in calls


def test_unchanged_mcp_config_does_not_restart_servers(monkeypatch):
    counts={'starts':0,'stops':0}
    class Server:
        def __init__(self,cfg): self.cfg,self.name,self.error=cfg,cfg['name'],None
        def start(self): counts['starts']+=1
        def stop(self): counts['stops']+=1
    monkeypatch.setattr(mcp_client,'MCPServer',Server)
    manager=mcp_client.MCPManager()
    manager._sleeper=object()
    config=[{'name':'one','command':'test'},{'name':'two','command':'test'}]
    manager._configure(config)
    first=manager.servers['one']
    manager._configure(config)
    assert counts=={'starts':2,'stops':0} and manager.servers['one'] is first
    manager._configure([config[0],{**config[1],'args':['changed']}])
    assert counts=={'starts':3,'stops':1} and manager.servers['one'] is first


def test_failed_mcp_request_does_not_leak_pending_futures(monkeypatch):
    server=mcp_client.MCPServer({'name':'test','command':'python'})
    monkeypatch.setattr(server,'_send',Mock(side_effect=OSError('closed')))
    try: server.request('tools/list',{})
    except OSError: pass
    assert server._pending=={}
