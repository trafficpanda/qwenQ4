import asyncio
import json
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from storage import Store
from tools import ToolKit
import app as web


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / 'jobs.sqlite3')
    yield s
    s.db.close()


def request(message):
    return {'message': message, 'files': [], 'model': 'qwen4-q4', 'profile': 'developer', 'context': 32768, 'max_output': 512, 'max_steps': 0, 'effort': 'off'}


class Engine:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.state = {'context': 32768, 'model': 'qwen4-q4'}
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
    async def ensure(self, model, context):
        pass
    async def count(self, messages, tools=None, effort='off'):
        return 100, True
    async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            await self.release.wait()
        latest = next(m['content'] for m in reversed(messages) if m['role'] == 'user')
        await chunk('Answer: ' + latest, {})
        return 'Answer: ' + latest, [], {}


@pytest.mark.asyncio
async def test_fifo_queue_does_not_inject_future_user_before_activation(store):
    engine = Engine(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    try:
        first = worker.start(chat['id'], request('FIRST'))
        await engine.started.wait()
        first_task = worker.tasks[first['id']]
        second = worker.start(chat['id'], request('SECOND'))
        second_task = worker.tasks[second['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (second['id'],))['status'] == 'queued'
        assert not any(m['content'] == 'SECOND' for m in store.messages(chat['id']))
        engine.release.set()
        await asyncio.gather(first_task, second_task)
        assert [m['content'] for m in store.messages(chat['id'])] == ['FIRST', 'Answer: FIRST', 'SECOND', 'Answer: SECOND']
        assert all(r['status'] == 'complete' for r in store.rows('SELECT status FROM runs'))
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_promoted_queue_message_is_applied_once_at_safe_boundary(store, monkeypatch):
    engine = Engine(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    monkeypatch.setattr(web, 'store', store); monkeypatch.setattr(web, 'agent', worker)
    try:
        first = worker.start(chat['id'], request('FIRST'))
        await engine.started.wait(); first_task = worker.tasks[first['id']]
        second = worker.start(chat['id'], request('STEER'))
        second_task = worker.tasks[second['id']]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
            queued = (await client.get(f'/api/chats/{chat["id"]}/queue')).json()
            assert [r['status'] for r in queued['items']] == ['running', 'queued']
            promoted = await client.post(f'/api/runs/{second["id"]}/steer')
            assert promoted.status_code == 200
        assert not any(m['content'] == 'STEER' for m in store.messages(chat['id']))
        engine.release.set(); await asyncio.gather(first_task, second_task)
        assert engine.calls == 2
        assert store.one('SELECT status FROM runs WHERE id=?', (second['id'],))['status'] == 'steered'
        assert len([m for m in store.messages(chat['id']) if m['content'] == 'STEER']) == 1
        assert store.messages(chat['id'])[-1]['content'] == 'Answer: STEER'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_unlimited_agent_finishes_beyond_thirty_steps(store, monkeypatch):
    class Many(Engine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.calls += 1
            if self.calls <= 35:
                partial = f'Section {self.calls}: ' + 'Useful findings. ' * 30
                await chunk(partial, {})
                return partial, [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {}
            return 'Finished after 35 tool steps', [], {}
    engine = Many(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def result(*args):
        return {'entries': [engine.calls]}
    monkeypatch.setattr(kit, 'call', result)
    try:
        run = worker.start(chat['id'], request('Long file task'))
        await worker.tasks[run['id']]
        assert engine.calls == 36
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        assert store.messages(chat['id'])[-1]['content'] == 'Finished after 35 tool steps'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_unstarted_queue_survives_restart_without_duplicate_message(store):
    engine = Engine(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    try:
        async with engine.lock:
            run = worker.start(chat['id'], request('Persisted queue'))
            await asyncio.sleep(0)
            await worker.stop(run['id'], reason='shutdown')
            assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'queued'
            assert not store.messages(chat['id'])
        replacement_engine = Engine(); replacement_engine.release.set()
        replacement = Agent(store, replacement_engine, kit)
        replacement.restore_queue()
        task = replacement.tasks[run['id']]
        await task
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        assert len([m for m in store.messages(chat['id']) if m['role'] == 'user']) == 1
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_cancel_pending_job_before_coroutine_starts(store):
    engine = Engine(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], request('Never execute'))
        await worker.stop(run['id'])
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'cancelled'
        assert not store.messages(chat['id'])
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_created_file_download_is_stable_across_chunks(store, monkeypatch, tmp_path):
    import tools as module
    from storage import DATA
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'workspace_path', lambda p: tmp_path / p)
    kit = ToolKit(store); chat = store.create_chat()
    store.execute('INSERT INTO runs(id,chat_id,status,model,profile,created,updated) VALUES(?,?,?,?,?,?,?)', ('export', chat['id'], 'running', 'qwen4-q4', 'developer', 1, 1))
    try:
        first = await kit.call('files', {'action': 'write', 'path': 'report.md', 'content': 'FIRST\n'}, chat['id'], 'developer', asyncio.Event())
        second = await kit.call('files', {'action': 'append', 'path': 'report.md', 'content': 'SECOND\n'}, chat['id'], 'developer', asyncio.Event())
        assert first['artifact'] == second['artifact']
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
            response = await client.get(second['artifact'])
            assert response.status_code == 200 and response.text == 'FIRST\nSECOND\n'
        assert len(kit.write_backups) == 1
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_network_resubmission_is_idempotent(store):
    engine = Engine(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    try:
        body = {**request('Deliver once'), 'client_id': 'same-network-submission'}
        first = worker.start(chat['id'], body)
        await engine.started.wait()
        task = worker.tasks[first['id']]
        again = worker.start(chat['id'], body)
        assert again['id'] == first['id'] and again['duplicate']
        assert len(store.rows('SELECT * FROM runs')) == 1
        engine.release.set(); await task
        assert len([m for m in store.messages(chat['id']) if m['role'] == 'user']) == 1
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_ui_history_page_is_bounded_and_full_message_downloadable(store, monkeypatch):
    monkeypatch.setattr(web, 'store', store)
    chat = store.create_chat()
    for i in range(160):
        store.message(chat['id'], 'user', 'x' * 40000 if i == 159 else str(i))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
        view = (await client.get(f'/api/chats/{chat["id"]}?view=1')).json()
        assert len(view['messages']) == 150 and view['older_before']
        last = view['messages'][-1]
        assert len(last['content']) < 20000 and last['extra']['full_message_url']
        download = await client.get(last['extra']['full_message_url'])
        assert download.text == 'x' * 40000
        older = (await client.get(f'/api/chats/{chat["id"]}/messages', params={'before':view['older_before']})).json()
        assert len(older['messages']) == 10 and older['older_before'] is None
        assert len(store.messages(chat['id'])) == 160


@pytest.mark.asyncio
async def test_script_generated_binary_can_be_exported_without_modifying_source(store, monkeypatch, tmp_path):
    import tools as module
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    monkeypatch.setattr(module, 'workspace_path', lambda p: tmp_path / p)
    body = b'PK\x00\xffresult binary bytes'
    (tmp_path / 'result.zip').write_bytes(body)
    kit = ToolKit(store); chat = store.create_chat()
    try:
        result = await kit.call('files', {'action': 'export', 'path': 'result.zip'}, chat['id'], 'developer', asyncio.Event())
        assert 'error' not in result and result['exported'] == 'result.zip'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://testserver') as client:
            downloaded = await client.get(result['artifact'])
            assert downloaded.content == body
        assert (tmp_path / 'result.zip').read_bytes() == body
    finally:
        await kit.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('repeated', [False, True])
async def test_unlimited_task_reports_and_continues_beyond_twelve_steps(store, monkeypatch, repeated):
    monkeypatch.setattr('agent.PROGRESS_INTERVAL_SECONDS', 0)
    class Working(Engine):
        reports = 0
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            if 'Write a concise progress update' in messages[0]['content']:
                assert not tools and effort == 'off'
                self.reports += 1
                answer = f'Промежуточный результат {self.reports}: реальные данные.'
                await chunk(answer, {})
                return answer, [], {}
            assert not any('Промежуточный результат' in m.get('content', '') for m in messages)
            self.calls += 1
            if self.calls > 30:
                await chunk('Finished with all results.', {})
                return 'Finished with all results.', [], {}
            return '', [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {}
    engine = Working(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def result(*args):
        return {'entries': [] if repeated else [engine.calls]}
    monkeypatch.setattr(kit, 'call', result)
    try:
        run = worker.start(chat['id'], request('Research file'))
        await worker.tasks[run['id']]
        state = store.one('SELECT * FROM runs WHERE id=?', (run['id'],))
        assert state['status'] == 'complete', state
        assert engine.calls == 31 and engine.reports == (1 if repeated else 30)
        rows = store.messages(chat['id'])
        assert len([r for r in rows if r['role'] == 'user']) == 1
        assert len([r for r in rows if r['extra'].get('progress_report')]) == engine.reports
        assert rows[-1]['content'] == 'Finished with all results.'
        from storage import DATA
        artifact = (DATA / 'artifacts' / f'{run["id"]}-answer.md').read_text()
        assert 'Промежуточный результат 1' in artifact and 'Finished with all results.' in artifact
    finally:
        await kit.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cached,expected_step', [(0, 1), (23900, None)])
async def test_progress_token_budget_excludes_cached_prompt_tokens(store, monkeypatch, cached, expected_step):
    monkeypatch.setattr('agent.PROGRESS_TOKEN_SECONDS', 0)
    class Working(Engine):
        report_steps = []
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            if 'Write a concise progress update' in messages[0]['content']:
                self.report_steps.append(self.calls)
                await chunk('Проверенные результаты', {})
                return 'Проверенные результаты', [], {}
            self.calls += 1
            if self.calls > 4:
                return 'Done', [], {}
            return '', [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {'usage': {'prompt_tokens':24000, 'completion_tokens':20, 'prompt_tokens_details':{'cached_tokens':cached}}}
    engine = Working(); engine.report_steps = []; kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def result(*args):
        return {'entries': [engine.calls]}
    monkeypatch.setattr(kit, 'call', result)
    try:
        run = worker.start(chat['id'], request('Research file'))
        await worker.tasks[run['id']]
        assert (engine.report_steps[0] if engine.report_steps else None) == expected_step
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_report_failure_preserves_partial_and_does_not_stop_task(store, monkeypatch):
    monkeypatch.setattr('agent.PROGRESS_INTERVAL_SECONDS', 0)
    class Working(Engine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            if 'Write a concise progress update' in messages[0]['content']:
                await chunk('Saved report fragment', {})
                raise RuntimeError('Report stream failed')
            self.calls += 1
            if self.calls > 4:
                return 'Final result', [], {}
            return '', [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {}
    engine = Working(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def result(*args):
        return {'entries': [engine.calls]}
    monkeypatch.setattr(kit, 'call', result)
    try:
        run = worker.start(chat['id'], request('Research file'))
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?', (run['id'],))['status'] == 'complete'
        report = next(r for r in store.messages(chat['id']) if r['extra'].get('progress_report'))
        assert report['content'] == 'Saved report fragment' and report['extra']['status'] == 'error'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_progress_report_keeps_working_prefix_and_tools_for_cache(store):
    prefix = [{'role':'system','content':'Original agent instructions'}, {'role':'user','content':'Original task'}, {'role':'assistant','content':'Existing useful result'}]
    schemas = [{'type':'function','function':{'name':'files'}}]
    class Cached(Engine):
        async def generate_report(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            assert messages[:-1] == prefix
            assert tools == schemas and effort == 'off'
            assert 'Write a concise progress update' in messages[-1]['content']
            await chunk('Visible checkpoint without cache reset', {})
            return 'Visible checkpoint without cache reset', [], {}
        async def generate(self, *args, **kwargs):
            raise AssertionError('Report must preserve working cache')
    kit = ToolKit(store); worker = Agent(store, Cached(), kit); chat = store.create_chat()
    store.message(chat['id'], 'user', 'Original task')
    try:
        await worker.publish_progress(chat['id'], 'cache-check', asyncio.Event(), 512, prefix, schemas)
        report = store.messages(chat['id'])[-1]
        assert report['content'] == 'Visible checkpoint without cache reset'
        assert report['extra']['status'] == 'complete' and report['extra']['progress_report']
        assert len(prefix) == 3
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_progress_time_budget_publishes_after_long_tool_call(store, monkeypatch):
    import agent as agent_module
    from types import SimpleNamespace
    now = [0]
    class Working(Engine):
        reports = 0
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            if 'Write a concise progress update' in messages[0]['content']:
                self.reports += 1
                return 'Useful progress', [], {}
            self.calls += 1
            if self.calls > 1:
                return 'Done', [], {}
            return '', [{'id':'c1','type':'function','function':{'name':'files','arguments':'{"action":"list"}'}}], {}
    engine = Working(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def long_tool(*args):
        now[0] = 181
        return {'entries':['done']}
    import time
    monkeypatch.setattr(agent_module, 'time', SimpleNamespace(monotonic=lambda:now[0],time=time.time))
    monkeypatch.setattr(kit, 'call', long_tool)
    try:
        run = worker.start(chat['id'], request('Research file'))
        await worker.tasks[run['id']]
        assert engine.reports == 1 and engine.calls == 2
        assert store.one('SELECT status FROM runs WHERE id=?',(run['id'],))['status'] == 'complete'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_report_request_keeps_tools_but_disables_execution(store):
    from engine import Engine as RealEngine
    schemas = [{'type':'function','function':{'name':'files','parameters':{'type':'object'}}}]
    seen = []
    def respond(request):
        body = json.loads(request.content)
        assert body['tools'] == schemas and body['tool_choice'] == 'none'
        assert body['messages'][0]['content'] == 'Unchanged working prefix'
        seen.append(body)
        return httpx.Response(200, text='data: '+json.dumps({'choices':[{'delta':{'content':'Real streamed report'},'finish_reason':'stop'}]})+'\n\ndata: [DONE]\n\n')
    engine = RealEngine(store)
    await engine.client.aclose()
    engine.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    engine.state.update(model='qwen4-q4')
    parts = []
    async def chunk(part, meta):
        parts.append(part)
    try:
        text, calls, meta = await engine.generate_report([{'role':'system','content':'Unchanged working prefix'},{'role':'user','content':'Report current progress'}], schemas, 512, chunk, asyncio.Event())
        assert len(seen) == 1 and text == ''.join(parts) == 'Real streamed report'
        assert calls == []
    finally:
        await engine.client.aclose()


@pytest.mark.asyncio
async def test_quick_work_keeps_history_without_periodic_chat_reports(store, monkeypatch):
    import agent as agent_module
    import time
    from types import SimpleNamespace
    monkeypatch.setattr(agent_module, 'time', SimpleNamespace(monotonic=lambda: 0, time=time.time))
    class Working(Engine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            assert 'Write a concise progress update' not in messages[0]['content']
            for message in messages:
                if message.get('tool_calls'):
                    assert not message['content']
            self.calls += 1
            if self.calls > 8:
                await chunk('Useful final result', {})
                return 'Useful final result', [], {}
            narration = f'ROUTINE_NARRATION_{self.calls}: reading the next file.'
            await chunk(narration, {})
            return narration, [{'id':f'c{self.calls}','type':'function','function':{'name':'files','arguments':'{"action":"list"}'}}], {'usage':{'prompt_tokens':24000}}
    engine = Working(); kit = ToolKit(store); worker = Agent(store,engine,kit); chat=store.create_chat()
    async def result(*args):
        return {'entries':[engine.calls]}
    monkeypatch.setattr(kit,'call',result)
    try:
        run=worker.start(chat['id'],request('Research file'))
        await worker.tasks[run['id']]
        assert store.one('SELECT status FROM runs WHERE id=?',(run['id'],))['status']=='complete'
        rows=store.messages(chat['id'])
        assert not any(r['extra'].get('progress_report') for r in rows)
        assert len([r for r in rows if r['extra'].get('process')]) == 8
        assert len([r for r in rows if r['role']=='tool']) == 8
        assert all('ROUTINE_NARRATION_' in r['content'] for r in rows if r['extra'].get('process'))
        from agent import history_messages
        projected=history_messages(rows)
        assert 'ROUTINE_NARRATION_' not in json.dumps(projected)
        assert len([r for r in projected if r['role']=='tool'])==8
        assert projected[-1]['content']=='Useful final result'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_progress_update_uses_only_new_tool_evidence(store):
    class Reporting(Engine):
        async def generate(self,messages,tools,max_tokens,chunk,cancel,effort='off'):
            assert 'NEW_RESULT' in messages[-1]['content']
            assert 'OLD_RESULT' not in messages[-1]['content']
            assert 'Already reported' in messages[0]['content']
            assert max_tokens <= 384
            return 'New useful finding',[],{}
    kit=ToolKit(store);worker=Agent(store,Reporting(),kit);chat=store.create_chat()
    store.message(chat['id'],'user','Analyze the files')
    store.message(chat['id'],'tool','OLD_RESULT',{'name':'files'})
    checkpoint=store.message(chat['id'],'assistant','Previous finding',{'progress_report':True})
    store.message(chat['id'],'tool','NEW_RESULT',{'name':'files'})
    try:
        await worker.publish_progress(chat['id'],'new-evidence',asyncio.Event(),512,since_id=checkpoint)
        rows=store.messages(chat['id'])
        assert rows[-1]['content']=='New useful finding'
        assert any(r['content']=='OLD_RESULT' for r in rows)
    finally:
        await kit.close()
