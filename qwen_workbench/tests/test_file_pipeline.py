import asyncio
from pathlib import Path
import sys
import json
import shlex
import subprocess

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from documents import write_document
from publish_document import publish
from storage import Store
from tools import ToolKit, check_heredocs
import tools as tool_module


@pytest.mark.parametrize('command', [
    "cat > file <<'EOF'\npartial\n",
    'python3 - <<END\nprint(1)\n',
    'cat <<A <<B\nfirst\nA\nsecond\n',
    'cat <<EOF\n' + 'x'*5000 + '\nEOF\n',
])
def test_incomplete_or_large_heredoc_is_rejected(command):
    assert check_heredocs(command)


@pytest.mark.parametrize('command', [
    "cat <<'EOF'\nПривет, café, $(literal)\nEOF\n",
    'cat <<-EOF\n\tvalue\n\tEOF\n',
    'cat <<A <<B\nfirst\nA\nsecond\nB\n',
    'echo "<<EOF"', 'cat <<< text', 'echo $((1 << 2))',
    'python3 -c \'print("<<EOF")\'',
])
def test_complete_heredocs_and_quoted_literals_remain_supported(command):
    assert check_heredocs(command) is None


class Engine:
    state={'context':16384}
    def __init__(self,body):self.body=body
    async def count(self,*args):return 100,True
    async def generate(self,messages,tools,max_tokens,chunk,cancel,effort='off'):
        assert max_tokens >= 2048
        await chunk(self.body,{})
        return self.body,[],{'finish_reason':'stop'}


@pytest.mark.asyncio
async def test_external_python_is_staged_validated_and_atomically_transferred(tmp_path,monkeypatch):
    root=tmp_path/'workspace';root.mkdir()
    project=tmp_path/'external project';project.mkdir()
    target=project/"captions 'test'.py"
    target.write_text('OLD = True\n')
    monkeypatch.setattr(tool_module,'ROOT',root)
    store=Store(tmp_path/'state.db')
    body='CAPTIONS = {"ru": "Привет", "es": "café", "tr": "güzel"}\n'
    try:
        result=await write_document(Engine(body),store,'','external-stage',{'path':str(target),'instructions':'Create UTF-8 Python data'},[],128,asyncio.Event())
        assert not result['partial'] and result['publish_required']
        prepared=Path(result['saved'])
        assert prepared.is_relative_to(root) and prepared.read_text()==body
        assert target.read_text()=='OLD = True\n'
        assert str(target)==result['requested_destination'] and len(result['publish_command'])<1500
        transferred=json.loads(subprocess.run(shlex.split(result['publish_command']),check=True,capture_output=True,text=True).stdout)
        assert target.read_bytes()==body.encode('utf-8')
        assert Path(transferred['backup']).read_text()=='OLD = True\n'
        assert Path(transferred['backup']).is_relative_to(root)
        assert 'перенос' in store.messages('')[-1]['content']
    finally:store.db.close()


@pytest.mark.asyncio
async def test_invalid_python_preserves_original_and_draft(tmp_path,monkeypatch):
    monkeypatch.setattr(tool_module,'ROOT',tmp_path)
    target=tmp_path/'existing.py';target.write_text('VALID = True\n')
    store=Store(tmp_path/'state.db')
    try:
        result=await write_document(Engine('DATA = {"ru": "unfinished'),store,'','invalid-python',
            {'path':'existing.py','instructions':'Write Python data'},[],128,asyncio.Event())
        assert result['partial'] and result['error'] and result['artifact']
        assert target.read_text()=='VALID = True\n' and not store.messages('')
    finally:store.db.close()


def test_transfer_refuses_invalid_python_without_touching_destination(tmp_path):
    prepared=tmp_path/'prepared.txt';prepared.write_text('DATA = {')
    target=tmp_path/'existing.py';target.write_text('VALID = True\n')
    with pytest.raises(SyntaxError):publish(prepared,target)
    assert target.read_text()=='VALID = True\n'
    assert not list(tmp_path.glob('*.qwen-backup-*'))


@pytest.mark.asyncio
async def test_shell_guard_prevents_partial_overwrite(tmp_path,monkeypatch):
    monkeypatch.setattr(tool_module,'ROOT',tmp_path)
    target=tmp_path/'existing.py';target.write_text('VALID = True\n')
    store=Store(tmp_path/'state.db');kit=ToolKit(store)
    try:
        result=await kit.call('shell',{'command':"cat > existing.py <<'EOF'\nDATA = {\n"},'','developer',asyncio.Event())
        assert result['not_executed'] and result['error']
        assert target.read_text()=='VALID = True\n'
    finally:await kit.close();store.db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('action',['write','append'])
async def test_small_python_edits_also_reject_invalid_content(tmp_path,monkeypatch,action):
    monkeypatch.setattr(tool_module,'ROOT',tmp_path)
    target=tmp_path/'existing.py';target.write_text('VALID = True\n')
    store=Store(tmp_path/'state.db');kit=ToolKit(store)
    try:
        result=await kit.call('files',{'action':action,'path':'existing.py','content':'DATA = {\n'},'','developer',asyncio.Event())
        assert result['error'] and result['original_preserved'] and result['artifact']
        assert target.read_text()=='VALID = True\n'
    finally:await kit.close();store.db.close()
