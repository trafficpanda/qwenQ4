import asyncio
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from engine import AppError, Engine
from json_repair import try_repair_json, validate_tool_call
from storage import Store
from tools import SCHEMAS, ToolKit


@pytest.mark.parametrize('raw', [
    '{"command":"printf partial', '{"name":"shell","arg',
    '{"command":"safe","time', '{"path":"x","content":"unfinished',
    '{"timeout":12', '{"items":[1,2', '{"command":"trailing\\',
    '{"command":"one","command":"two"}', '{"x":NaN}',
    '{"x":[]}garbage', '{"x":[}', '{', '[]', None,
])
def test_ambiguous_or_incomplete_arguments_are_never_guessed(raw):
    assert try_repair_json(raw) is None


@pytest.mark.parametrize('raw,expected', [
    ('{"command":"printf \\\"hi\\\""', {'command':'printf \\"hi\\"'.replace('\\"','"')}),
    ('{"path":"путь/файл.md","content":"Строка\\nдругая"', {'path':'путь/файл.md','content':'Строка\nдругая'}),
    ('{"nested":{"list":["a","b"]', {'nested':{'list':['a','b']}}),
    ('{"timeout":12}', {'timeout':12}),
])
def test_only_missing_container_delimiters_are_repaired(raw, expected):
    assert try_repair_json(raw) == expected


@pytest.mark.parametrize('name,args', [
    ('shell', {}), ('shell', {'command':12}), ('shell', {'command':'x','timeout':True}),
    ('shell', {'command':'x','unexpected':'value'}), ('shell', {'command':' '}),
    ('files', {'action':'write','path':'x'}), ('files', {'action':'unknown'}),
    ('write_document', {'path':'x','instructions':'x'*1001}),
    ('not_enabled', {}),
])
def test_invalid_tool_semantics_rejected_before_execution(name,args):
    call = {'function':{'name':name,'arguments':json.dumps(args)}}
    with pytest.raises(ValueError):
        validate_tool_call(call, list(SCHEMAS.values()))


def sse(events):
    return ''.join('data: '+json.dumps(event)+'\n\n' for event in events) + 'data: [DONE]\n\n'


@pytest.mark.asyncio
async def test_sse_parser_error_preserves_partial_calls_without_returning_executable_batch(tmp_path):
    store = Store(tmp_path/'sse.sqlite3'); engine = Engine(store)
    await engine.client.aclose()
    error_events = [
        {'choices':[{'delta':{'content':'Already visible partial text'}}]},
        {'choices':[{'delta':{'tool_calls':[{'index':0,'id':'partial','function':{'name':'shell','arguments':'{"command":"printf part'}}]}}]},
        {'error':{'message':'failed to parse tool call arguments: Unterminated string'}},
    ]
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,text=sse(error_events))))
    engine.state.update(model='qwen4-q4')
    parts = []
    async def chunk(part, meta):
        parts.append(part)
    try:
        with pytest.raises(AppError) as failure:
            await engine.generate([{'role':'user','content':'Do task'}], [SCHEMAS['shell']], 128, chunk, asyncio.Event())
        error = failure.value
        assert error.code == 'tool_arguments'
        assert error.partial_calls[0]['function']['arguments'] == '{"command":"printf part'
        assert error.partial_text == ''.join(parts) == 'Already visible partial text'
    finally:
        await engine.client.aclose(); store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('final_answer', [False, True])
async def test_constrained_fallback_uses_grammar_and_hides_protocol_json(tmp_path,final_answer):
    store = Store(tmp_path/'grammar.sqlite3')
    class Counting(Engine):
        async def count(self,*args,**kwargs):
            return 100,True
    engine = Counting(store); engine.state.update(model='qwen4-q4')
    await engine.client.aclose()
    envelope = {'tool':'respond','arguments':{}} if final_answer else {'tool':'shell','arguments':{'command':'printf RECOVERED_OK'}}
    requests = []
    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if final_answer and len(requests) == 2:
            assert 'response_format' not in body and 'tools' not in body
            return httpx.Response(200,text=sse([{'choices':[{'delta':{'content':'Useful final answer'},'finish_reason':'length'}]}]))
        assert 'tools' not in body and body['max_tokens'] >= 2048
        assert body['reasoning_effort'] == 'off'
        schema = body['response_format']['json_schema']['schema']
        assert schema['oneOf'][0]['properties']['tool']['enum'] == ['shell']
        assert schema['oneOf'][0]['properties']['arguments']['properties']['command']['maxLength'] == 1500
        assert schema['oneOf'][-1]['properties']['arguments']['properties'] == {}
        return httpx.Response(200,text=sse([{'choices':[{'delta':{'content':json.dumps(envelope)},'finish_reason':'stop'}]}]))
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    parts = []
    async def chunk(part,meta):
        parts.append(part)
    try:
        text,calls,meta = await engine.recover_tool_call([{'role':'user','content':'Run command'}],[SCHEMAS['shell']],128,chunk,asyncio.Event(),diagnostic='bad arguments')
        assert meta['structured_recovery']
        if final_answer:
            assert text == ''.join(parts) == 'Useful final answer' and not calls
            assert meta['finish_reason'] == 'length' and len(requests) == 2
        else:
            assert text == '' and not ''.join(parts)
            assert json.loads(calls[0]['function']['arguments']) == envelope['arguments']
    finally:
        await engine.client.aclose(); store.db.close()


@pytest.mark.parametrize('raw,expected', [
    ('{"command":"printf first\nprintf second"}', {'command':'printf first\nprintf second'}),
    ('{"content":"a\tb\rc"', {'content':'a\tb\rc'}),
    ('{"content":"line\\nnext\tend"}', {'content':'line\nnext\tend'}),
])
def test_control_character_repair_preserves_existing_escapes(raw,expected):
    assert try_repair_json(raw) == expected


@pytest.mark.asyncio
async def test_cut_off_recovery_is_never_executed_and_preserves_diagnostic(tmp_path):
    store = Store(tmp_path/'cutoff.sqlite3')
    class Counting(Engine):
        async def count(self,*args,**kwargs):
            return 100,True
    engine = Counting(store); engine.state.update(model='qwen4-q4')
    await engine.client.aclose()
    partial = '{"tool":"shell","arguments":{"command":"printf partial'
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req:
        httpx.Response(200,text=sse([{'choices':[{'delta':{'content':partial},'finish_reason':'length'}]}]))))
    async def chunk(part,meta):
        assert not part
    try:
        with pytest.raises(AppError) as failure:
            await engine.recover_tool_call([{'role':'user','content':'Run command'}],[SCHEMAS['shell']],128,chunk,asyncio.Event())
        assert failure.value.partial_text == partial
        assert failure.value.generation_meta['finish_reason'] == 'length'
    finally:
        await engine.client.aclose(); store.db.close()


@pytest.mark.asyncio
async def test_agent_switches_to_structured_recovery_and_executes_once(tmp_path,monkeypatch):
    store = Store(tmp_path/'agent.sqlite3'); executed = []
    class Recovering:
        lock = asyncio.Lock()
        state = {'context':8192,'model':'qwen4-q4'}
        attempts = 0
        recovered = 0
        async def ensure(self,*args):
            pass
        async def count(self,*args,**kwargs):
            return 100,True
        async def generate(self,messages,tools,max_tokens,chunk,cancel,effort='off'):
            self.attempts += 1
            if self.attempts == 1:
                raise AppError('tool_arguments','Bad native stream','Unterminated string')
            assert len(executed) == 1
            await chunk('Done after recovery',{})
            return 'Done after recovery',[],{}
        async def recover_tool_call(self,messages,tools,max_tokens,chunk,cancel,diagnostic=''):
            self.recovered += 1
            if executed:
                assert not diagnostic and len(executed) == 1
                await chunk('Done after recovery',{})
                return 'Done after recovery',[],{'structured_recovery':True}
            assert self.attempts == 1
            assert 'Unterminated string' in diagnostic
            return '',[{'id':'recovered','type':'function','function':{'name':'shell','arguments':'{"command":"printf RECOVERED"}'}}],{'structured_recovery':True}
    kit = ToolKit(store); engine = Recovering(); worker = Agent(store,engine,kit); chat = store.create_chat()
    async def execute(name,args,*rest):
        executed.append((name,args))
        return {'exit_code':0,'output':'RECOVERED'}
    monkeypatch.setattr(kit,'call',execute)
    try:
        run = worker.start(chat['id'],{'message':'Run shell command','model':'qwen4-q4','profile':'developer','files':[],'context':8192,'max_output':128,'max_steps':0})
        await worker.tasks[run['id']]
        state = store.one('SELECT * FROM runs WHERE id=?',(run['id'],))
        assert state['status'] == 'complete',state
        assert engine.recovered == 2 and engine.attempts == 1 and len(executed) == 1
        assert store.messages(chat['id'])[-1]['content'] == 'Done after recovery'
    finally:
        await kit.close();store.db.close()
