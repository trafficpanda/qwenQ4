import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from project_memory import ProjectMemory


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / 'vault'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    (root / 'iona').mkdir()
    (root / 'README.md').write_text('Shared project context\n')
    (root / 'iona/MEMORY.md').write_text('IONA index\nDeployment: confirmed in source\nNext task: tests\n')
    for args in (['add', '.'], ['-c', 'user.name=Memory Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'Fixture']):
        subprocess.run(['git', '-C', str(root), *args], check=True)
    memory = ProjectMemory(root / '.git', remote=str(root))
    memory.checked = time.monotonic()
    return memory, root


@pytest.mark.asyncio
async def test_memory_list_search_and_paged_read_are_read_only(vault):
    memory, root = vault
    original = (await memory.revision())
    listing = await memory.call({'action': 'list', 'query': 'iona'})
    assert listing['paths'] == ['iona/MEMORY.md']
    found = await memory.call({'action': 'search', 'query': 'Deployment'})
    assert found['matches'][0]['path'] == 'iona/MEMORY.md'
    assert found['matches'][0]['line'] == '2'
    page = await memory.call({'action': 'read', 'path': 'iona/MEMORY.md', 'lines': 1})
    assert page['text'] == 'IONA index' and page['next_line'] == 2
    second = await memory.call({'action': 'read', 'path': 'iona/MEMORY.md', 'start_line': 2, 'lines': 1})
    assert second['text'].startswith('Deployment:') and second['read_only']
    assert page['revision'] == original == await memory.revision()
    assert not subprocess.check_output(['git', '-C', str(root), 'status', '--porcelain'])
    assert not (await memory.call({'action': 'search', 'query': 'missing term'}))['matches']


@pytest.mark.asyncio
async def test_memory_rejects_write_actions_and_bad_paths_before_fetch(vault, monkeypatch):
    memory, _ = vault
    async def forbidden():
        raise AssertionError('No fetch expected')
    monkeypatch.setattr(memory, 'snapshot', forbidden)
    for action in ('write', 'push', 'commit', 'delete'):
        assert 'error' in await memory.call({'action': action})
    for path in ('../secret.md', '/tmp/secret.md', '-file.md', 'file.md\x00', 'image.png'):
        with pytest.raises(ValueError):
            await memory.call({'action': 'read', 'path': path})


@pytest.mark.asyncio
async def test_memory_offline_fallback_reports_cached_revision(vault, monkeypatch):
    memory, _ = vault
    memory.checked = 0
    original = memory.git
    async def offline(*args, **kwargs):
        if args[0] == 'fetch':
            raise RuntimeError('Network unavailable')
        return await original(*args, **kwargs)
    monkeypatch.setattr(memory, 'git', offline)
    page = await memory.call({'action': 'read', 'path': 'README.md'})
    assert page['cached_copy'] and 'Network unavailable' in page['warning']
    assert page['text'] == 'Shared project context'


@pytest.mark.asyncio
async def test_unconfigured_memory_does_not_read_cache_or_access_network(tmp_path, monkeypatch):
    monkeypatch.delenv('QWEN_MEMORY_REMOTE', raising=False)
    memory = ProjectMemory(tmp_path/'private-cache.git')
    async def forbidden(*args,**kwargs):
        raise AssertionError('No Git calls without explicit configuration')
    monkeypatch.setattr(memory,'git',forbidden)
    for action in ('status','list','search','read'):
        result = await memory.call({'action':action,'query':'example','path':'README.md'})
        assert result['configured'] is False
    assert not memory.cache.exists()
