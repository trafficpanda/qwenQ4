import asyncio
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent import Agent
from documents import write_document
from engine import AppError
from storage import Store
from tools import ToolKit
import tools as tool_module


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / 'documents.sqlite3')
    yield s
    s.db.close()


@pytest.mark.asyncio
async def test_long_document_is_streamed_without_json_and_continues(store, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    class Engine:
        state = {'context': 8192}
        calls = 0
        async def count(self, *args):
            return 100, True
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            assert tools is None
            self.calls += 1
            body = ('Quotes: "a" \\ backslash\n' * 1000) if self.calls == 1 else 'THE END'
            await chunk(body, {})
            return body, [], {'finish_reason': 'length' if self.calls == 1 else 'stop'}
    engine = Engine()
    result = await write_document(engine, store, '', 'doc-stream', {'path':'report.md','instructions':'Write the report'}, [{'role':'user','content':'Source facts'}], 128, asyncio.Event())
    assert result['partial'] is False and engine.calls == 2
    expected = 'Quotes: "a" \\ backslash\n' * 1000 + 'THE END'
    assert (tmp_path/'report.md').read_text() == expected
    assert result['bytes'] == len(expected.encode())
    assert result['artifact'].startswith('/api/artifacts/')


@pytest.mark.asyncio
async def test_stopped_document_keeps_original_and_partial_download(store, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    (tmp_path/'report.md').write_text('ORIGINAL')
    class Engine:
        state = {'context': 8192}
        async def count(self, *args):
            return 100, True
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            await chunk('PARTIAL', {})
            raise asyncio.CancelledError()
    result = await write_document(Engine(), store, '', 'doc-stop', {'path':'report.md','instructions':'Write report'}, [], 128, asyncio.Event())
    assert result['cancelled'] and result['partial'] and result['artifact']
    assert store.messages('')[-1]['content'] == 'PARTIAL'
    assert store.one("SELECT seq FROM events WHERE run_id='doc-stop' AND type='delta'")
    assert (tmp_path/'report.md').read_text() == 'ORIGINAL'


@pytest.mark.asyncio
async def test_file_creation_json_failure_switches_to_plain_document_writer(store, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    class Engine:
        state = {'context': 8192}
        lock = asyncio.Lock()
        round = 0
        async def ensure(self, *args):
            pass
        async def count(self, *args, **kwargs):
            return 100, True
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            self.round += 1
            if self.round == 1:
                await chunk('Теперь создаю файл:', {})
                raise AppError('tool_arguments', 'Truncated JSON', 'missing closing quote')
            if self.round == 2:
                assert [t['function']['name'] for t in tools] == ['write_document']
                return '', [{'id':'doc','type':'function','function':{'name':'write_document','arguments':'{"path":"result.md","instructions":"Write report"}'}}], {}
            if self.round == 3:
                assert tools is None
                await chunk('A document much longer than its tool metadata.\n' * 100, {})
                return 'A document much longer than its tool metadata.\n' * 100, [], {'finish_reason':'stop'}
            assert any(m['role']=='tool' and 'result.md' in m['content'] for m in messages)
            await chunk('Готово: файл сохранён.', {})
            return 'Готово: файл сохранён.', [], {}
    kit = ToolKit(store); worker = Agent(store, Engine(), kit); chat = store.create_chat()
    try:
        run = worker.start(chat['id'], {'message':'Создай файл с отчётом','files':[],'model':'qwen4-q4','profile':'developer','context':8192,'max_output':128,'max_steps':0})
        await worker.tasks[run['id']]
        state = store.one('SELECT status,error FROM runs WHERE id=?',(run['id'],))
        assert state['status']=='complete',state
        assert (tmp_path/'result.md').stat().st_size>4000
        failed = [m for m in store.messages(chat['id']) if m.get('extra',{}).get('recovery')]
        assert len(failed)==1 and failed[0]['content']=='Теперь создаю файл:'
        assert store.messages(chat['id'])[-1]['content']=='Готово: файл сохранён.'
    finally:
        await kit.close()


@pytest.mark.asyncio
async def test_append_document_supplies_existing_tail_and_keeps_backup(store, tmp_path, monkeypatch):
    monkeypatch.setattr(tool_module, 'ROOT', tmp_path)
    (tmp_path/'report.md').write_text('ORIGINAL')
    class Engine:
        state = {'context': 8192}
        async def count(self, *args):
            return 100, True
        async def generate(self, messages, tools, max_tokens, chunk, cancel, effort='off'):
            assert messages[-2]['content'] == 'ORIGINAL'
            await chunk(' APPENDED', {})
            return ' APPENDED', [], {'finish_reason': 'stop'}
    result = await write_document(Engine(), store, '', 'doc-append', {'path':'report.md','instructions':'Add a section','append':True}, [], 128, asyncio.Event())
    assert result['partial'] is False and result['backup']
    assert (tmp_path/'report.md').read_text() == 'ORIGINAL APPENDED'
