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
        run = worker.start(chat['id'], request('Long task'))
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
async def test_repeated_unchanged_tool_results_stop_with_saved_history(store, monkeypatch):
    class Loop(Engine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.calls += 1
            return '', [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {}
    engine = Loop(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def unchanged(*args):
        return {'entries': []}
    monkeypatch.setattr(kit, 'call', unchanged)
    try:
        run = worker.start(chat['id'], request('Inspect'))
        await worker.tasks[run['id']]
        state = store.one('SELECT * FROM runs WHERE id=?', (run['id'],))
        assert engine.calls == 4
        assert json.loads(state['error'])['code'] == 'no_progress'
        assert len([m for m in store.messages(chat['id']) if m['role'] == 'tool']) == 4
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_checkpoint_publishes_result_after_twelve_silent_steps(store, monkeypatch):
    class Silent(Engine):
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.calls += 1
            if self.calls == 13:
                assert not tools and 'Publish the useful results' in messages[0]['content']
                await chunk('Results so far; next section remains.', {})
                return 'Results so far; next section remains.', [], {}
            return '', [{'id': f'c{self.calls}', 'type': 'function', 'function': {'name': 'files', 'arguments': '{"action":"list"}'}}], {}
    engine = Silent(); kit = ToolKit(store); worker = Agent(store, engine, kit); chat = store.create_chat()
    async def changing(*args):
        return {'entries': [engine.calls]}
    monkeypatch.setattr(kit, 'call', changing)
    try:
        run = worker.start(chat['id'], request('Research'))
        await worker.tasks[run['id']]
        state = store.one('SELECT * FROM runs WHERE id=?', (run['id'],))
        assert engine.calls == 13
        assert json.loads(state['error'])['code'] == 'checkpoint'
        assert store.messages(chat['id'])[-1]['content'] == 'Results so far; next section remains.'
    finally:
        await kit.close()
