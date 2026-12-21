import asyncio
import io
import json
from pathlib import Path
import sys
import time

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from storage import Store, ROOT
from engine import AppError
from agent import Agent, history_messages
from tools import ToolKit, workspace_path, process, extract_file
import app as web


@pytest.fixture
def store(tmp_path):
    result = Store(tmp_path / 'test.sqlite3')
    yield result
    result.db.close()


@pytest.mark.asyncio
async def test_chat_isolation_attachment_and_errors_are_json(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    transport = httpx.ASGITransport(app=web.app)
    async with httpx.AsyncClient(transport=transport, base_url='http://testserver') as client:
        first = (await client.post('/api/chats', json={'title': 'First'})).json()
        second = (await client.post('/api/chats', json={'title': 'Second'})).json()
        store.message(first['id'], 'user', 'Private first conversation')
        upload = await client.post(f'/api/chats/{first["id"]}/files', files={'files': ('notes.txt', b'Important project fact: 4729', 'text/plain')})
        assert upload.status_code == 200
        file_id = upload.json()[0]['id']
        assert not (await client.get(f'/api/chats/{second["id"]}')).json()['messages']
        assert not (await client.get(f'/api/chats/{second["id"]}')).json()['files']
        detail = (await client.get(f'/api/chats/{first["id"]}')).json()
        assert detail['files'][0]['id'] == file_id
        assert (await client.get('/api/does-not-exist')).headers['content-type'].startswith('application/json')
        invalid = await client.post('/api/models/select', json={'model': 'bad', 'context': 1})
        assert invalid.status_code == 422 and invalid.json()['error']['code'] == 'validation'
        blocked = await client.post('/api/chats', json={}, headers={'Origin': 'https://untrusted.example'})
        assert blocked.status_code == 403
        for item in store.rows('SELECT path FROM files'):
            Path(item['path']).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_ssh_option_injection_rejected(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        result = await client.post('/api/settings/ssh', json={'name': 'evil', 'host': '-oProxyCommand=touch /tmp/not-allowed'})
        assert result.status_code == 400
        good = await client.post('/api/settings/ssh', json={'name': 'staging', 'host': 'staging.example', 'user': 'deploy'})
        assert good.status_code == 200
        assert store.setting('ssh_profiles')[0]['host'] == 'staging.example'


def test_paths_do_not_escape_workspace(tmp_path):
    with pytest.raises(AppError):
        workspace_path('../../../../etc/passwd')
    link = ROOT / 'qwen_workbench/data/artifacts/test-outside-link'
    link.symlink_to(tmp_path)
    try:
        with pytest.raises(AppError):
            workspace_path(str(link / 'anything'))
    finally:
        link.unlink()


@pytest.mark.asyncio
async def test_tools_permissions_and_shell_timeout(store):
    kit = ToolKit(store)
    chat = store.create_chat()
    try:
        denied = await kit.call('shell', {'command': 'echo SHOULD_NOT_RUN'}, chat['id'], 'assistant', asyncio.Event())
        assert 'error' in denied
        denied_write = await kit.call('files', {'action': 'write', 'path': 'not-created.txt', 'content': 'x'}, chat['id'], 'assistant', asyncio.Event())
        assert 'error' in denied_write and not (ROOT / 'not-created.txt').exists()
        started = time.monotonic()
        result = await process(['/bin/sh', '-c', 'echo started; sleep 20; echo MUST_NOT_COMPLETE'], timeout=.3)
        assert time.monotonic() - started < 5
        assert 'started' in result['output'] and 'MUST_NOT_COMPLETE' not in result['output']
        assert result['notice']
    finally:
        await kit.close()


def test_docx_and_spreadsheet_extraction(tmp_path):
    from docx import Document
    from openpyxl import Workbook
    doc = Document(); doc.add_paragraph('Contract number 49271')
    path = tmp_path / 'test.docx'; doc.save(path)
    assert '49271' in extract_file(path, path.name)[0]
    book = Workbook(); book.active.append(['Revenue', 12345]); path = tmp_path / 'test.xlsx'; book.save(path)
    assert '12345' in extract_file(path, path.name)[0]


def test_history_drops_orphan_tool_calls_but_preserves_completed_actions():
    rows = [
        {'role': 'user', 'content': 'Do it', 'extra': {}},
        {'role': 'assistant', 'content': '', 'extra': {'tool_calls': [
            {'id': 'a', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{}'}},
            {'id': 'b', 'type': 'function', 'function': {'name': 'files', 'arguments': '{}'}}]}},
        {'role': 'tool', 'content': 'already completed', 'extra': {'tool_call_id': 'a', 'name': 'shell'}},
    ]
    result = history_messages(rows)
    assert [c['id'] for c in result[1]['tool_calls']] == ['a']
    assert result[2]['content'] == 'already completed'


def test_history_and_runs_survive_restart(tmp_path):
    path = tmp_path / 'persist.sqlite3'; first = Store(path)
    chat = first.create_chat('Persistent'); first.message(chat['id'], 'user', 'Remember 8271')
    first.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('run', chat['id'], 'running', 'qwen4-q4', 'assistant', 1, 1))
    first.db.close(); second = Store(path, recover=True)
    assert second.messages(chat['id'])[0]['content'] == 'Remember 8271'
    assert second.one('SELECT status FROM runs WHERE id=?', ('run',))['status'] == 'interrupted'
    second.db.close()


class FakeEngine:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.state = {'context': 8192, 'model': 'qwen4-q4'}
        self.round = 0

    async def ensure(self, model, context):
        self.state.update(model=model, context=context)

    async def count(self, messages, tools=None, effort="off"):
        return sum(len(m['content']) for m in messages) // 3 + 50, True

    async def generate(self, messages, tools, max_tokens, chunk, cancel, effort="off"):
        self.round += 1
        if self.round == 1:
            return '', [{'id': 'test-call', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{"command":"printf agent-tool-ok"}'}}], {}
        assert messages[-1]['role'] == 'tool' and 'agent-tool-ok' in messages[-1]['content']
        await chunk('Готово: agent-tool-ok', {})
        return 'Готово: agent-tool-ok', [], {'seconds': .1}


@pytest.mark.asyncio
async def test_agent_executes_tool_and_returns_result(store):
    kit = ToolKit(store); engine = FakeEngine(); worker = Agent(store, engine, kit)
    chat = store.create_chat(); request = {'message': 'Run the shell command', 'files': [], 'model': 'qwen4-q4',
        'profile': 'developer', 'context': 8192, 'max_output': 512, 'max_steps': 5}
    try:
        run = worker.start(chat['id'], request)
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        rows = store.messages(chat['id'])
        assert any(r['role'] == 'tool' and 'agent-tool-ok' in r['content'] for r in rows)
        assert rows[-1]['content'] == 'Готово: agent-tool-ok'
        timing = store.one("SELECT data FROM events WHERE run_id=? AND type='first_text'", (run['id'],))
        assert timing and json.loads(timing['data'])['seconds'] >= 0
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_model_failure_keeps_partial_answer_and_can_retry(store):
    class Broken(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort="off"):
            await chunk('Saved partial text', {})
            raise httpx.ConnectError('Server stopped')
    engine = Broken(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    request = {'message': 'A real request', 'files': [], 'model': 'qwen4-q4', 'profile': 'assistant', 'context': 8192, 'max_output': 512, 'max_steps': 3}
    try:
        run = worker.start(chat['id'], request); await worker.tasks[run['id']]
        result = store.one('SELECT * FROM runs WHERE id=?', (run['id'],))
        assert result['status'] == 'error' and json.loads(result['error'])['code'] == 'offline'
        assert store.messages(chat['id'])[-1]['content'] == 'Saved partial text'
        from storage import DATA
        assert (DATA / 'artifacts' / f'{run["id"]}-answer.md').read_text() == 'Saved partial text'
        assert any(m['content'] == 'Saved partial text' for m in history_messages(store.messages(chat['id'])))
        retry = worker.start(chat['id'], request, retry=True); await worker.tasks[retry['id']]
        assert len([m for m in store.messages(chat['id']) if m['role'] == 'user']) == 1
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_context_compaction_preserves_full_history_and_search(store):
    class Summarizer(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort="off"):
            assert tools is None
            return 'Контрольный факт OLDFACT7319 сохранён.', [], {}
    engine = Summarizer(); kit = ToolKit(store); worker = Agent(store, engine, kit)
    chat = store.create_chat()
    store.message(chat['id'], 'user', 'OLDFACT7319 ' + 'x' * 13000)
    store.message(chat['id'], 'assistant', 'Понял.')
    store.message(chat['id'], 'user', 'y' * 8000)
    store.message(chat['id'], 'assistant', 'Понял.')
    store.message(chat['id'], 'user', 'Что за контрольный факт?')
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('compact', chat['id'], 'running', 'qwen4-q4', 'assistant', 1, 1))
    try:
        result = await worker.context(chat['id'], 'assistant', kit.schemas('assistant'), 2048, 'compact', asyncio.Event())
        assert store.chat(chat['id'])['summary_until'] > 0
        assert 'OLDFACT7319' in result[0]['content']
        assert len(store.messages(chat['id'])) == 5
        assert store.search(chat['id'], 'OLDFACT7319')
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_stream_without_finish_marker_is_reported_as_error(store):
    from engine import Engine
    engine = Engine(store)
    await engine.client.aclose()
    engine.state['model'] = 'qwen4-q4'
    async def transport(request):
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    pieces = []
    async def chunk(part, meta):
        pieces.append(part)
    try:
        with pytest.raises(AppError) as error:
            await engine.generate([{'role': 'user', 'content': 'hello'}], None, 128, chunk, asyncio.Event())
        assert error.value.code == 'stream_interrupted'
        assert ''.join(pieces) == 'partial'
    finally:
        await engine.client.aclose()


@pytest.mark.asyncio
async def test_shutdown_marks_run_interrupted_and_preserves_partial(store):
    started = asyncio.Event()
    class Waiting(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort="off"):
            await chunk('Сохранённый частичный ответ', {})
            started.set()
            await asyncio.Event().wait()
    kit = ToolKit(store); worker = Agent(store, Waiting(), kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], {'message': 'Test restart', 'files': [], 'model': 'qwen4-q4', 'profile': 'assistant', 'context': 8192, 'max_output': 512, 'max_steps': 3})
        await asyncio.wait_for(started.wait(), 2)
        await worker.stop(run['id'], reason='shutdown')
        result = store.one('SELECT * FROM runs WHERE id=?', (run['id'],))
        assert result['status'] == 'interrupted'
        assert 'перезапущено' in json.loads(result['error'])['message']
        assert store.messages(chat['id'])[-1]['content'] == 'Сохранённый частичный ответ'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_reasoning_effort_reaches_engine_and_trace_is_not_answer(store):
    from engine import Engine
    engine = Engine(store)
    await engine.client.aclose()
    engine.state['model'] = 'qwen4-q4'
    observed = {}
    async def transport(request):
        observed.update(json.loads(request.content))
        events = [
            {'choices': [{'delta': {'reasoning_content': 'internal model trace'}}]},
            {'choices': [{'delta': {'content': '4'}}]},
            {'choices': [{'delta': {}, 'finish_reason': 'stop'}]},
        ]
        body = ''.join('data: ' + json.dumps(event) + '\n\n' for event in events) + 'data: [DONE]\n\n'
        return httpx.Response(200, content=body.encode())
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    chunks = []
    async def chunk(part, meta):
        chunks.append((part, meta))
    try:
        answer, calls, meta = await engine.generate([{'role': 'user', 'content': '2+2'}], None, 512, chunk, asyncio.Event(), effort='low')
        assert observed['reasoning_effort'] == 'low'
        assert observed['chat_template_kwargs']['enable_thinking'] is True
        assert observed['reasoning_budget_tokens'] == 256
        assert answer == '4' and not calls
        assert ''.join(text for text, _ in chunks) == '4'
        assert any(info.get('reasoning') for _, info in chunks)
        assert meta['reasoning_characters'] == len('internal model trace')
    finally:
        await engine.client.aclose()


@pytest.mark.asyncio
async def test_invalid_reasoning_mode_returns_json_validation_error(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    chat = store.create_chat()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        response = await client.post(f'/api/chats/{chat["id"]}/runs', json={'message': 'Test', 'effort': 'unsupported'})
        assert response.status_code == 422 and response.json()['error']['code'] == 'validation'


@pytest.mark.asyncio
async def test_retry_uses_new_effort_and_output_budget(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    chat = store.create_chat()
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('failed', chat['id'], 'error', 'qwen4-q4', 'assistant', 1, 1))
    original = {'message': 'Original question', 'files': [], 'model': 'qwen4-q4', 'profile': 'assistant', 'effort': 'xhigh', 'context': 8192, 'max_output': 2048, 'max_steps': 5}
    store.event('failed', 'request', original)
    observed = {}
    class Recorder:
        def start(self, chat_id, request, retry=False):
            observed.update(request); observed['is_retry'] = retry
            return {'id': 'new-run', 'status': 'queued'}
    monkeypatch.setattr(web, 'agent', Recorder())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        response = await client.post('/api/runs/failed/retry', json={'effort': 'off', 'max_output': 512})
        assert response.status_code == 200
        assert observed['effort'] == 'off' and observed['max_output'] == 512
        assert observed['message'] == 'Original question' and observed['is_retry']


@pytest.mark.asyncio
async def test_plain_chat_does_not_send_agent_tools_unnecessarily(store):
    kit = ToolKit(store); worker = Agent(store, FakeEngine(), kit); chat = store.create_chat()
    try:
        assert worker.schemas(chat['id'], 'assistant') == []
        assert len(worker.system(chat['id'], 'assistant')) < len(worker.system(chat['id'], 'developer'))
        store.execute('INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?)', ('attachment', chat['id'], 'note.txt', '/not-used', 'fact', 'text/plain', 4, '', 1))
        assert [x['function']['name'] for x in worker.schemas(chat['id'], 'assistant')] == ['files']
        store.execute('UPDATE chats SET summary_until=1,summary=? WHERE id=?', ('saved facts', chat['id']))
        assert {x['function']['name'] for x in worker.schemas(chat['id'], 'assistant')} == {'files', 'memory_search'}
        assert 'enable_tools' in {x['function']['name'] for x in worker.schemas(chat['id'], 'developer')}
        assert 'shell' in {x['function']['name'] for x in kit.schemas('developer')}
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_profile_switch_preserves_existing_dialogue(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        chat = (await client.post('/api/chats', json={})).json()
        assert chat['profile'] == 'developer'
        store.message(chat['id'], 'user', 'Keep this history')
        for profile in ('operator', 'assistant', 'developer'):
            response = await client.patch(f'/api/chats/{chat["id"]}/profile', json={'profile': profile})
            assert response.status_code == 200 and response.json()['profile'] == ('developer' if profile == 'operator' else profile)
            detail = (await client.get(f'/api/chats/{chat["id"]}')).json()
            assert detail['messages'][0]['content'] == 'Keep this history'
        invalid = await client.patch(f'/api/chats/{chat["id"]}/profile', json={'profile': 'invalid'})
        assert invalid.status_code >= 400
        assert store.chat(chat['id'])['profile'] == 'developer'


@pytest.mark.asyncio
async def test_generation_waits_past_thirty_minutes_without_read_timeout(store, monkeypatch):
    import engine as engine_module
    engine = engine_module.Engine(store)
    await engine.client.aclose()
    engine.state['model'] = 'qwen4-q8'
    elapsed = [0]
    class LongStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            elapsed[0] = 3601
            yield b'data: {"choices":[{"delta":{"content":"done"}}]}\n\n'
            yield b'data: [DONE]\n\n'
    async def transport(request):
        assert request.extensions['timeout']['read'] is None
        assert request.extensions['timeout']['connect'] == 10
        return httpx.Response(200, stream=LongStream())
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    # Replace only this module's clock; do not modify asyncio's clock.
    from types import SimpleNamespace
    monkeypatch.setattr(engine_module, 'time', SimpleNamespace(monotonic=lambda: elapsed[0]))
    async def chunk(part, meta):
        pass
    try:
        answer, calls, meta = await engine.generate([{'role': 'user', 'content': 'wait'}], None, 128, chunk, asyncio.Event())
        assert answer == 'done' and meta['seconds'] >= 3601
        cancelled = asyncio.Event(); cancelled.set()
        with pytest.raises(asyncio.CancelledError):
            await engine.generate([{'role': 'user', 'content': 'stop'}], None, 128, chunk, cancelled)
    finally:
        await engine.client.aclose()


@pytest.mark.asyncio
async def test_agent_loads_capabilities_then_uses_http_and_ssh_without_mode_switch(store, monkeypatch):
    executed = []
    class Selecting(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.round += 1
            names = {t['function']['name'] for t in tools}
            def call(cid, name, args):
                return {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}
            if self.round == 1:
                assert names == {'enable_tools'} and not executed
                return '', [call('load', 'enable_tools', {'names': ['ssh', 'http_request']})], {}
            assert {'ssh', 'http_request', 'enable_tools'} == names
            if self.round == 2:
                assert not executed
                return '', [call('web', 'http_request', {'url': 'https://example.invalid'}), call('host', 'ssh', {'profile': 'test', 'command': 'pwd'})], {}
            assert executed == ['http_request', 'ssh']
            assert any(m['role'] == 'tool' and 'host-result' in m['content'] for m in messages)
            await chunk('Done from actual tool results', {})
            return 'Done from actual tool results', [], {}
    kit = ToolKit(store)
    async def execute(name, args, chat_id, profile, cancel):
        assert profile == 'developer' and name in ('ssh', 'http_request')
        executed.append(name)
        return {'output': 'host-result' if name == 'ssh' else 'website-result'}
    monkeypatch.setattr(kit, 'call', execute)
    worker = Agent(store, Selecting(), kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], {'message': 'Proceed with the task', 'files': [], 'model': 'qwen4-q4', 'profile': 'developer', 'context': 8192, 'max_output': 512, 'max_steps': 5})
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        assert executed == ['http_request', 'ssh']
        assert len([m for m in store.messages(chat['id']) if m['role'] == 'tool']) == 3
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_explicit_ssh_request_loads_ssh_but_not_unrelated_tools(store):
    kit = ToolKit(store); worker = Agent(store, FakeEngine(), kit); chat = store.create_chat()
    try:
        store.message(chat['id'], 'user', 'Подключись по SSH и проверь сервер')
        names = {s['function']['name'] for s in worker.schemas(chat['id'], 'developer')}
        assert names == {'enable_tools', 'ssh'}
        assert {s['function']['name'] for s in kit.schemas('developer')} >= {'ssh', 'computer', 'browser', 'http_request'}
    finally:
        await kit.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['engine', 'arguments'])
async def test_bad_tool_json_recovers_without_executing_partial_batch(store, monkeypatch, failure):
    executed = []
    class Repairing(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.round += 1
            def call(cid, args):
                return {'id': cid, 'type': 'function', 'function': {'name': 'files', 'arguments': args}}
            if self.round == 1:
                if failure == 'engine':
                    raise AppError('tool_arguments', 'Failed parsing', 'missing closing quote')
                return '', [call('valid-but-not-run', '{"action":"write","path":"x","content":"first"}'), call('bad', '{"action":"write","content":"unfinished')], {}
            assert 'files' in {x['function']['name'] for x in tools}
            if self.round == 2:
                assert 'Regenerate the next call as valid JSON' in messages[0]['content']
                assert not executed
                return '', [call('fixed', '{"action":"write","path":"x","content":"small chunk"}')], {}
            assert len(executed) == 1
            await chunk('Done', {})
            return 'Done', [], {}
    kit = ToolKit(store)
    async def execute(name, args, chat_id, profile, cancel):
        executed.append(args)
        return {'saved': 'x'}
    monkeypatch.setattr(kit, 'call', execute)
    worker = Agent(store, Repairing(), kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], {'message': 'Create a file document', 'files': [], 'model': 'qwen4-q4', 'profile': 'developer', 'context': 8192, 'max_output': 512, 'max_steps': 5})
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        assert executed == [{'action': 'write', 'path': 'x', 'content': 'small chunk'}]
        assert store.messages(chat['id'])[-1]['content'] == 'Done'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_tool_json_repair_is_bounded_and_other_errors_not_retried(store):
    from engine import model_error
    assert model_error('Failed to parse tool call arguments as JSON: missing closing quote').code == 'tool_arguments'
    for code, expected in [('tool_arguments', 3), ('offline', 1)]:
        class Broken(FakeEngine):
            async def generate(self, *args, **kwargs):
                self.round += 1
                raise AppError(code, 'Test error')
        kit = ToolKit(store); engine = Broken(); worker = Agent(store, engine, kit); chat = store.create_chat()
        try:
            run = worker.start(chat['id'], {'message': 'Test recovery', 'files': [], 'model': 'qwen4-q4', 'profile': 'developer', 'context': 8192, 'max_output': 512, 'max_steps': 5})
            await worker.tasks[run['id']]
            assert engine.round == expected
            assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'error'
            assert not [m for m in store.messages(chat['id']) if m['role'] == 'tool']
        finally:
            await kit.close()


def test_file_append_preserves_existing_content_and_permissions(store, monkeypatch, tmp_path):
    import tools as tool_module
    monkeypatch.setattr(tool_module, 'workspace_path', lambda p: tmp_path / p)
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    kit = ToolKit(store)
    kit.files({'action': 'write', 'path': 'plan.md', 'content': 'First\n'}, '', 'developer')
    kit.files({'action': 'append', 'path': 'plan.md', 'content': 'Second\n'}, '', 'developer')
    assert (tmp_path / 'plan.md').read_text() == 'First\nSecond\n'
    assert 'error' in kit.files({'action': 'append', 'path': 'plan.md', 'content': 'FORBIDDEN'}, '', 'assistant')
    assert (tmp_path / 'plan.md').read_text() == 'First\nSecond\n'
    asyncio.run(kit.close())


@pytest.mark.asyncio
async def test_long_text_continues_automatically_without_duplicate_user_message(store):
    class LongAnswer(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.round += 1
            if self.round == 1:
                await chunk('First part.', {})
                return 'First part.', [], {'finish_reason': 'length'}
            assert 'Continue the previous unfinished answer' in messages[0]['content']
            assert any(m['role'] == 'assistant' and m['content'] == 'First part.' for m in messages)
            await chunk('Second part.', {})
            return 'Second part.', [], {'finish_reason': 'stop'}
    kit = ToolKit(store); worker = Agent(store, LongAnswer(), kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], {'message': 'Write a long answer', 'files': [], 'model': 'qwen4-q4', 'profile': 'assistant', 'context': 8192, 'max_output': 128, 'max_steps': 5})
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        rows = store.messages(chat['id'])
        assert len([r for r in rows if r['role'] == 'user']) == 1
        assert [r['content'] for r in rows if r['role'] == 'assistant'] == ['First part.', 'Second part.']
    finally:
        await kit.close()


def test_legacy_corrupt_call_is_removed_from_prompt_but_successful_results_survive():
    good = {'id': 'good', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{"command":"pwd"}'}}
    bad = {'id': 'bad', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{"command":"unfinished'}}
    rows = [
        {'role': 'user', 'content': 'Do the task', 'extra': {}},
        {'role': 'assistant', 'content': '', 'extra': {'status': 'complete', 'tool_calls': [good, bad]}},
        {'role': 'tool', 'content': 'SUCCESS /project', 'extra': {'tool_call_id': 'good', 'name': 'shell'}},
        {'role': 'tool', 'content': 'Arguments invalid; not executed', 'extra': {'tool_call_id': 'bad', 'name': 'shell'}},
    ]
    result = history_messages(rows)
    assert [x['id'] for x in result[1]['tool_calls']] == ['good']
    assert result[2]['content'] == 'SUCCESS /project' and len(result) == 3
    assert len(rows[1]['extra']['tool_calls']) == 2  # Do not mutate stored history.


@pytest.mark.asyncio
async def test_retry_converts_legacy_parser_error_to_repair_hint(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    chat = store.create_chat()
    error = {'code': 'model_error', 'detail': 'Failed to parse tool call arguments as JSON'}
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,error,created,updated) VALUES(?,?,?,?,?,?,?,?)', ('legacy', chat['id'], 'error', 'qwen4-q8', 'developer', json.dumps(error), 1, 1))
    original = {'message': 'Original task', 'files': [], 'model': 'qwen4-q8', 'profile': 'developer', 'context': 32768, 'max_output': 2048, 'max_steps': 30}
    store.event('legacy', 'request', original)
    observed = {}
    class Recorder:
        def start(self, chat_id, request, retry=False):
            observed.update(request)
            return {'id': 'new'}
    monkeypatch.setattr(web, 'agent', Recorder())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        response = await client.post('/api/runs/legacy/retry', json={})
        assert response.status_code == 200 and observed['retry_error'] == 'tool_arguments'
        assert observed['message'] == 'Original task'


@pytest.mark.asyncio
async def test_unload_model_refuses_active_work_and_marks_idle_engine_offline(monkeypatch):
    called = []
    class Idle:
        lock = asyncio.Lock()
        state = {'phase': 'ready', 'model': 'qwen4-q8'}
        async def stop_llama(self):
            called.append(True)
    engine = Idle(); monkeypatch.setattr(web, 'engine', engine)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        async with engine.lock:
            response = await client.post('/api/models/unload')
            assert response.status_code == 409 and not called
        response = await client.post('/api/models/unload')
        assert response.status_code == 200 and called == [True]
        assert engine.state['phase'] == 'offline'


@pytest.mark.asyncio
async def test_huge_single_message_is_paged_without_changing_original(store):
    kit = ToolKit(store); worker = Agent(store, FakeEngine(), kit); chat = store.create_chat()
    body = 'BEGIN GOAL\n' + 'Long single line content ' * 7000 + '\nEND GOAL'
    store.message(chat['id'], 'user', body)
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('huge-input', chat['id'], 'running', 'qwen4-q4', 'assistant', 1, 1))
    try:
        schemas = []
        messages = await worker.context(chat['id'], 'assistant', schemas, 2048, 'huge-input', asyncio.Event())
        assert 'BEGIN GOAL' in messages[-1]['content'] and 'END GOAL' in messages[-1]['content']
        assert 'Full original saved:' in messages[-1]['content']
        assert 'files' in {x['function']['name'] for x in schemas}
        from storage import DATA
        path = DATA / 'context' / chat['id'] / (str(store.messages(chat['id'])[0]['id']) + '.txt')
        assert path.read_text() == body
        assert store.messages(chat['id'])[0]['content'] == body
        page = kit.page_text(body, {'offset': 100000, 'max_chars': 2000}, 'archived')
        assert page['text'] == body[100000:102000] and page['next_offset'] == 102000
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_long_single_agent_turn_compacts_completed_steps_and_keeps_goal(store):
    class Summarizer(FakeEngine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            assert tools is None
            self.round += 1
            return 'Task goal SINGLE_TURN_GOAL. Completed operations recorded; do not repeat them. Originals available through memory_search.', [], {}
    engine = Summarizer(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    store.message(chat['id'], 'user', 'SINGLE_TURN_GOAL: finish the task using prior results')
    for i in range(12):
        call = {'id': f'call-{i}', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{"command":"pwd"}'}}
        store.message(chat['id'], 'assistant', '', {'status': 'complete', 'tool_calls': [call]})
        store.message(chat['id'], 'tool', f'Completed step {i}: ' + 'x' * 5000, {'tool_call_id': call['id'], 'name': 'shell'})
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('single-turn', chat['id'], 'running', 'qwen4-q4', 'developer', 1, 1))
    try:
        schemas = worker.schemas(chat['id'], 'developer')
        messages = await worker.context(chat['id'], 'developer', schemas, 2048, 'single-turn', asyncio.Event())
        assert engine.round > 0 and store.chat(chat['id'])['summary_until'] > 0
        assert any(m['role'] == 'user' and 'SINGLE_TURN_GOAL' in m['content'] for m in messages)
        count, _ = await engine.count(messages, schemas)
        assert count <= 8192 - 2048 - 256
        calls = {x['id'] for m in messages for x in m.get('tool_calls', [])}
        assert all(m['tool_call_id'] in calls for m in messages if m['role'] == 'tool')
        assert len(store.messages(chat['id'])) == 25
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_continuation_wire_history_is_identical_for_count_and_generation(store):
    from engine import Engine, inference_messages
    original = [
        {'role': 'system', 'content': 'Task instructions'},
        {'role': 'user', 'content': 'Write a long answer'},
        {'role': 'assistant', 'content': 'FIRST PART'},
        {'role': 'assistant', 'content': 'SECOND PART'},
    ]
    snapshot = json.dumps(original)
    observed = {}
    engine = Engine(store); await engine.client.aclose(); engine.state['model'] = 'qwen4-q4'
    async def transport(request):
        body = json.loads(request.content)
        if request.url.path == '/apply-template':
            observed['count'] = body['messages']
            return httpx.Response(200, json={'prompt': 'formatted'})
        if request.url.path == '/tokenize':
            return httpx.Response(200, json={'tokens': [1, 2]})
        observed['generate'] = body['messages']
        assert body['messages'][-1]['role'] == 'user'
        assert body['messages'][-2]['content'] == 'FIRST PART\n\nSECOND PART'
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"DONE"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    async def chunk(part, meta):
        pass
    try:
        await engine.count(original)
        answer, _, _ = await engine.generate(original, None, 128, chunk, asyncio.Event())
        assert answer == 'DONE' and observed['count'] == observed['generate']
        assert json.dumps(original) == snapshot
        call = {'id': 'tool', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{}'}}
        tool_history = [{'role':'assistant','content':'','tool_calls':[call]}, {'role':'tool','content':'OK','tool_call_id':'tool'}, {'role':'assistant','content':'Done'}]
        clean = inference_messages(tool_history)
        assert clean[0]['tool_calls'] == [call] and clean[1]['tool_call_id'] == 'tool'
        assert clean[-1]['role'] == 'user'
        assert inference_messages(clean) == clean  # Repeated normalization is idempotent.
    finally:
        await engine.client.aclose()


@pytest.mark.asyncio
async def test_idle_unload_waits_for_active_work_and_releases_model(monkeypatch):
    from types import SimpleNamespace
    clock = [0]
    ticks = [0]
    stopped = []
    lock = asyncio.Lock()
    await lock.acquire()
    async def stop():
        stopped.append(clock[0])
    fake_engine = SimpleNamespace(lock=lock, state={'phase': 'ready'}, stop_llama=stop)
    async def sleep(seconds):
        ticks[0] += 1
        if ticks[0] == 1:
            clock[0] = 1000  # Active request must prevent unloading even after a long time.
        elif ticks[0] == 2:
            lock.release()
            clock[0] = 1299
        elif ticks[0] == 3:
            clock[0] = 1301
        else:
            raise asyncio.CancelledError()
    monkeypatch.setattr(web, 'engine', fake_engine)
    monkeypatch.setattr(web, 'agent', SimpleNamespace(tasks={}))
    monkeypatch.setattr(web, 'time', SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0]))
    monkeypatch.setattr(web, 'asyncio', SimpleNamespace(sleep=sleep))
    with pytest.raises(asyncio.CancelledError):
        await web.unload_when_idle()
    assert stopped == [1301]
    assert fake_engine.state['phase'] == 'offline'
