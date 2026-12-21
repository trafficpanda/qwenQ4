"""Read-only retrieval from the user's existing GitHub memory vault."""

import asyncio
import os
from pathlib import Path, PurePosixPath
import signal
import time

from storage import DATA

TEXT_SUFFIXES = {'.md', '.txt', '.rst', '.json', '.yaml', '.yml', '.csv'}


class ProjectMemory:
    def __init__(self, cache=None, remote=None):
        self.cache = Path(cache or DATA / 'memory-vault.git')
        self.remote = remote if remote is not None else os.environ.get('QWEN_MEMORY_REMOTE', '')
        self.lock = asyncio.Lock()
        self.checked = 0
        self.warning = None

    async def git(self, *args, allow_missing=False):
        env = {**os.environ, 'GIT_TERMINAL_PROMPT': '0',
               'GIT_SSH_COMMAND': 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=10'}
        process = await asyncio.create_subprocess_exec(
            'git', '--git-dir=' + str(self.cache), *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=env, start_new_session=True)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 120)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            raise
        if process.returncode and not (allow_missing and process.returncode == 1):
            raise RuntimeError(stderr.decode(errors='replace')[:1200] or 'Git memory read failed')
        return stdout.decode(errors='replace')

    async def revision(self):
        for ref in ('FETCH_HEAD', 'HEAD'):
            try:
                return (await self.git('rev-parse', '--verify', ref + '^{commit}')).strip()
            except RuntimeError:
                pass
        return None

    async def snapshot(self):
        if not self.remote:
            raise RuntimeError('Память проектов не настроена: укажите свой QWEN_MEMORY_REMOTE в .env.')
        if not (self.cache / 'HEAD').exists():
            self.cache.mkdir(parents=True, exist_ok=True)
            await self.git('init', '--bare', str(self.cache))
        warning = self.warning
        if time.monotonic() - self.checked >= 300 or not self.checked:
            try:
                # Fetch reads GitHub; never stage, commit, push or edit the source.
                await self.git('fetch', '--depth=1', '--no-tags', self.remote, 'HEAD')
                self.checked = time.monotonic()
                self.warning = warning = None
            except (RuntimeError, TimeoutError) as error:
                warning = 'Обновление недоступно; используется локальная копия: ' + str(error)
                self.warning = warning
                self.checked = time.monotonic()
        revision = await self.revision()
        if not revision:
            raise RuntimeError(warning or 'Нет локальной копии памяти. Проверьте SSH-доступ к GitHub.')
        return revision, warning

    @staticmethod
    def valid_path(value):
        path = PurePosixPath(value)
        if not value or value.startswith(('/', '-')) or '..' in path.parts or any(ord(c) < 32 for c in value):
            raise ValueError('Укажите относительный путь файла внутри репозитория памяти.')
        if path.suffix.lower() not in TEXT_SUFFIXES:
            raise ValueError('Доступно чтение текстовых документов памяти.')
        return path.as_posix()

    async def call(self, args):
        action = args.get('action')
        if action not in ('status', 'list', 'search', 'read'):
            return {'error': 'Память доступна только для чтения: status, list, search, read.'}
        if not self.remote:
            return {'configured': False, 'read_only': True, 'notice': 'Память проектов необязательна и не настроена. Для подключения своего Git-репозитория укажите QWEN_MEMORY_REMOTE в .env; для обычного чата это не требуется.'}
        query = str(args.get('query', '')).strip()
        if action == 'search' and (not query or len(query) > 200):
            return {'error': 'Для поиска укажите от 1 до 200 символов.'}
        path = self.valid_path(str(args.get('path', ''))) if action == 'read' else None
        async with self.lock:
            revision, warning = await self.snapshot()
            result = {'repository': 'Configured project memory', 'revision': revision, 'read_only': True,
                      'cached_copy': bool(warning), 'warning': warning}
            if action == 'status':
                return result
            if action == 'list':
                tree = await self.git('ls-tree', '-r', '--name-only', revision)
                paths = [p for p in tree.splitlines() if PurePosixPath(p).suffix.lower() in TEXT_SUFFIXES
                         and (not query or query.casefold() in p.casefold())]
                return {**result, 'paths': paths[:100], 'total': len(paths), 'truncated': len(paths) > 100}
            if action == 'search':
                output = await self.git('grep', '-n', '-i', '-F', '-m', '3', '-e', query, revision,
                                        '--', *['*' + s for s in sorted(TEXT_SUFFIXES)], allow_missing=True)
                matches = []
                for line in output.splitlines():
                    parts = line.split(':', 3)
                    if len(parts) == 4:
                        matches.append({'path': parts[1], 'line': parts[2], 'text': parts[3][:1200]})
                return {**result, 'matches': matches[:30], 'truncated': len(matches) > 30}
            # Pin the commit for all reads and return only the requested page.
            size = int((await self.git('cat-file', '-s', revision + ':' + path)).strip())
            if size > 2 * 1024 * 1024:
                return {**result, 'error': 'Документ больше 2 МиБ; выберите небольшой раздел памяти.'}
            text = await self.git('show', revision + ':' + path)
            lines = text.splitlines()
            start = max(1, int(args.get('start_line', 1)))
            count = max(1, min(200, int(args.get('lines', 100))))
            selected = []
            size = 0
            cut = False
            for line in lines[start - 1:start - 1 + count]:
                if size + len(line) + 1 > 24000:
                    cut = True
                    if not selected:
                        selected.append(line[:24000])
                    break
                selected.append(line)
                size += len(line) + 1
            page = '\n'.join(selected)
            following = start + len(selected)
            return {**result, 'path': path, 'start_line': start, 'total_lines': len(lines),
                    'text': page, 'truncated': cut,
                    'next_line': following if following <= len(lines) else None}
