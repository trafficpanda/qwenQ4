from contextlib import asynccontextmanager
import asyncio
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import time
import uuid
from typing import Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from agent import Agent
from engine import AppError, Engine
from storage import BASE, DATA, ROOT, Store
from tools import PROFILES, ToolKit, extract_file

SERVER_BUILD = hashlib.sha256(b''.join((BASE / name).read_bytes() for name in ('agent.py', 'engine.py', 'json_repair.py', 'tools.py', 'documents.py', 'document_layout.py', 'publish_document.py', 'static/app.js'))).hexdigest()[:12]

store = Store()
engine = Engine(store)
toolkit = ToolKit(store)
agent = Agent(store, engine, toolkit)


async def unload_when_idle():
    idle_since = time.monotonic()
    while True:
        await asyncio.sleep(15)
        if engine.lock.locked() or agent.tasks or engine.state['phase'] in ('loading', 'queued'):
            idle_since = time.monotonic()
            continue
        if engine.state['phase'] != 'ready':
            idle_since = time.monotonic()
            continue
        if time.monotonic() - idle_since >= 300:
            async with engine.lock:
                if not agent.tasks and engine.state['phase'] == 'ready':
                    await engine.stop_llama()
                    engine.state.update(phase='offline', error=None, since=time.time())
            idle_since = time.monotonic()


@asynccontextmanager
async def lifespan(app):
    store.execute("UPDATE runs SET status='interrupted',error='Приложение было перезапущено. История сохранена; повторите запрос.' WHERE status='running'")
    store.execute("UPDATE chats SET profile='developer' WHERE profile IN ('operator','researcher')")
    await engine.attach()
    agent.restore_queue()
    idle_task = asyncio.create_task(unload_when_idle())
    yield
    idle_task.cancel()
    try:
        await idle_task
    except asyncio.CancelledError:
        pass
    agent.shutting_down = True
    for run_id in list(agent.tasks):
        await agent.stop(run_id, reason='shutdown')
    await toolkit.close()
    await engine.stop_llama()
    await engine.client.aclose()


app = FastAPI(title='Qwen Workbench', lifespan=lifespan)


@app.middleware('http')
async def local_only(request: Request, call_next):
    host = request.headers.get('host', '').split(':')[0]
    if host not in ('127.0.0.1', 'localhost', 'testserver'):
        return JSONResponse({'error': {'code': 'host', 'message': 'Оболочка доступна только локально.'}}, status_code=403)
    origin = request.headers.get('origin')
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and origin:
        if origin not in ('http://127.0.0.1:18100', 'http://localhost:18100', 'http://testserver'):
            return JSONResponse({'error': {'code': 'origin', 'message': 'Запрос с постороннего сайта заблокирован.'}}, status_code=403)
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.exception_handler(AppError)
async def app_error(request, error):
    status = 409 if error.code in ('chat_busy', 'switch_busy') else 400
    return JSONResponse({'error': error.as_dict()}, status_code=status)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    return JSONResponse({'error': {'code': 'validation', 'message': 'Проверьте параметры запроса.', 'detail': str(error)}}, status_code=422)


@app.exception_handler(Exception)
async def unexpected_error(request, error):
    import traceback
    with (DATA / 'logs' / 'app-errors.log').open('a') as log:
        traceback.print_exc(file=log)
    return JSONResponse({'error': {'code': 'internal', 'message': 'Ошибка оболочки. История сохранена; подробности записаны в журнал.', 'detail': str(error)}}, status_code=500)


@app.get('/')
async def index():
    return FileResponse(BASE / 'static/index.html')


@app.get('/ready')
async def ready():
    return RedirectResponse('/')


@app.get('/service-worker.js')
async def clear_legacy_worker():
    # This application deliberately uses no service worker or offline HTML cache.
    from fastapi.responses import Response
    return Response("self.addEventListener('install',()=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil((async()=>{await self.registration.unregister();for(const k of await caches.keys())await caches.delete(k);})()));", media_type='application/javascript')


@app.api_route('/static/{name}', methods=['GET', 'HEAD'])
async def static_file(name: str):
    if name not in ('app.js', 'style.css'):
        raise HTTPException(404)
    return FileResponse(BASE / 'static' / name)


@app.get('/api/state')
async def state():
    if engine.state['phase'] == 'ready' and not engine.lock.locked() and not await engine.health():
        engine.state.update(phase='offline', error={'code': 'offline', 'message': 'Сервер модели остановился. История и интерфейс сохранены; нажмите «Загрузить модель».', 'detail': ''})
    return {'build': SERVER_BUILD, 'engine': {**engine.state, 'busy': engine.lock.locked()}, 'models': engine.catalog(), 'profiles': {k: PROFILES[k] for k in ('assistant', 'developer')},
            'settings': {'model': store.setting('model', os.environ.get('QWEN_DEFAULT_MODEL', 'qwen4-q4')), 'context': store.setting('context', 32768),
                         'max_output': store.setting('max_output', 2048), 'max_steps': store.setting('max_steps', 0),
                         'effort': store.setting('effort', 'off')},
            'limits': {'upload_mb': 100, 'shell_default_seconds': 180, 'shell_max_seconds': 900,
                       'model_request_seconds': None, 'tool_output_mb': 10, 'default_context': 32768,
                       'max_context': 131072, 'file_read_lines': 300, 'agent_max_steps': None},
            'workspace': str(ROOT), 'data_path': str(DATA), 'ssh_profiles': store.setting('ssh_profiles', [])}


class Selection(BaseModel):
    model: str
    context: int = Field(default=32768, ge=2048, le=131072)


@app.post('/api/models/select')
async def select_model(body: Selection):
    engine.switch(body.model, body.context)
    return {'accepted': True, 'state': engine.state}


@app.get('/api/models/log')
async def model_log():
    path = DATA / 'logs' / f'{engine.state.get("model")}.log'
    return {'text': path.read_text(errors='replace')[-24000:] if path.exists() else 'Журнал модели пока пуст.'}


@app.post('/api/models/unload')
async def unload_model():
    if engine.lock.locked() or engine.state['phase'] in ('loading', 'queued'):
        raise AppError('switch_busy', 'Сначала остановите запрос или дождитесь загрузки модели.')
    async with engine.lock:
        await engine.stop_llama()
        engine.state.update(phase='offline', error=None, since=time.time())
    return {'unloaded': True}


@app.get('/api/chats')
async def chats():
    return store.rows('SELECT id,title,created,updated,profile,summary_until FROM chats ORDER BY updated DESC')


class NewChat(BaseModel):
    title: str = 'Новый чат'
    profile: str = 'developer'


@app.post('/api/chats')
async def new_chat(body: NewChat):
    if body.profile in ('operator', 'researcher'):
        body.profile = 'developer'
    if body.profile not in PROFILES:
        raise AppError('profile', 'Неизвестный режим.')
    return store.create_chat(body.title[:100], body.profile)


def get_chat(identifier):
    row = store.chat(identifier)
    if not row:
        raise AppError('not_found', 'Чат не найден.')
    return row


def display_messages(rows):
    result = []
    for row in rows:
        extra = json.loads(row['extra']) if isinstance(row['extra'], str) else dict(row['extra'])
        content = '' if extra.get('document') else (row['content'] or '')
        if len(content) > 24000:
            content = content[:12000] + '\n… Полное сообщение доступно по ссылке. …\n' + content[-4000:]
            extra['full_message_url'] = f'/api/messages/{row["id"]}/download'
        if extra.get('tool_calls'):
            extra['tool_calls'] = [{**c, 'function': {**c['function'], 'arguments': str(c['function'].get('arguments', ''))[:2000]}} for c in extra['tool_calls']]
        result.append({**row, 'content': content, 'extra': extra})
    return result


@app.get('/api/chats/{identifier}/messages')
async def message_page(identifier: str, before: int, limit: int = 100):
    get_chat(identifier)
    rows = store.rows('SELECT * FROM messages WHERE chat_id=? AND id<? ORDER BY id DESC LIMIT ?', (identifier, before, max(1, min(150, limit))))[::-1]
    return {'messages': display_messages(rows), 'older_before': rows[0]['id'] if rows and store.one('SELECT id FROM messages WHERE chat_id=? AND id<? LIMIT 1', (identifier, rows[0]['id'])) else None}


@app.get('/api/messages/{identifier}/download')
async def download_message(identifier: int):
    row = store.one('SELECT * FROM messages WHERE id=?', (identifier,))
    if not row:
        raise HTTPException(404)
    path = DATA / 'artifacts' / f'message-{identifier}.txt'
    text = row['content'] or ''
    extra = json.loads(row['extra'])
    if extra.get('tool_calls'):
        text += '\n\n' + json.dumps(extra['tool_calls'], ensure_ascii=False, indent=2)
    path.write_text(text)
    return FileResponse(path, filename=f'message-{identifier}.txt')


@app.get('/api/chats/{identifier}')
async def chat_detail(identifier: str, view: bool = False):
    get_chat(identifier)
    if view:
        download_source = store.rows('SELECT * FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT 150', (identifier,))[::-1]
        messages = display_messages(download_source)
    else:
        messages = store.messages(identifier)
        download_source = messages
    downloads = {}
    for message in download_source:
        if message['role'] == 'tool':
            try:
                result = json.loads(message['content'])
                url = result.get('artifact', '') if isinstance(result, dict) else ''
                if url.startswith('/api/artifacts/'):
                    downloads[url] = {'url': url, 'name': result.get('saved') or result.get('exported') or 'Результат инструмента'}
            except (ValueError, TypeError):
                pass
    for event in store.rows("SELECT e.data FROM events e JOIN runs r ON r.id=e.run_id WHERE r.chat_id=? AND e.type='artifact' ORDER BY e.seq", (identifier,)):
        item = json.loads(event['data'])
        if item.get('url', '').startswith('/api/artifacts/'):
            downloads[item['url']] = item
    for run in store.rows('SELECT id FROM runs WHERE chat_id=? ORDER BY created', (identifier,)):
        path = DATA / 'artifacts' / f'{run["id"]}-answer.md'
        if path.exists():
            url = '/api/artifacts/' + path.name
            downloads[url] = {'url': url, 'name': 'Полный ответ.md'}
    return {**get_chat(identifier), 'messages': messages, 'downloads': list(downloads.values()), 'older_before': messages[0]['id'] if messages and view and store.one('SELECT id FROM messages WHERE chat_id=? AND id<? LIMIT 1', (identifier, messages[0]['id'])) else None,
            'files': store.rows('SELECT id,name,path,mime,size,notice,created FROM files WHERE chat_id=? ORDER BY created', (identifier,)),
            'runs': store.rows("SELECT * FROM runs WHERE chat_id=? AND (status IN ('running','queued','steering') OR id IN (SELECT id FROM runs WHERE chat_id=? ORDER BY created DESC LIMIT 50)) ORDER BY created DESC", (identifier, identifier))}


@app.patch('/api/chats/{identifier}')
async def rename_chat(identifier: str, body: NewChat):
    get_chat(identifier)
    store.execute('UPDATE chats SET title=?,updated=? WHERE id=?', (body.title[:100], time.time(), identifier))
    return get_chat(identifier)


class ProfileUpdate(BaseModel):
    profile: str


@app.patch('/api/chats/{identifier}/profile')
async def change_profile(identifier: str, body: ProfileUpdate):
    get_chat(identifier)
    if body.profile not in PROFILES:
        raise AppError('profile', 'Неизвестный режим.')
    if store.one("SELECT id FROM runs WHERE chat_id=? AND status IN ('queued','running')", (identifier,)):
        raise AppError('chat_busy', 'Дождитесь ответа или остановите запрос перед сменой режима.')
    profile = 'developer' if body.profile in ('operator', 'researcher') else body.profile
    store.execute('UPDATE chats SET profile=? WHERE id=?', (profile, identifier))
    return get_chat(identifier)


@app.delete('/api/chats/{identifier}')
async def delete_chat(identifier: str):
    get_chat(identifier)
    if store.one("SELECT id FROM runs WHERE chat_id=? AND status IN ('queued','running')", (identifier,)):
        raise AppError('chat_busy', 'Сначала остановите выполняющийся запрос.')
    for file in store.rows('SELECT path FROM files WHERE chat_id=?', (identifier,)):
        Path(file['path']).unlink(missing_ok=True)
    store.execute('DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE chat_id=?)', (identifier,))
    for table in ('runs', 'messages', 'files', 'chats'):
        store.execute(f'DELETE FROM {table} WHERE {"id" if table == "chats" else "chat_id"}=?', (identifier,))
    return {'deleted': True}


@app.get('/api/chats/{identifier}/export')
async def export_chat(identifier: str):
    data = await chat_detail(identifier)
    return JSONResponse(data, headers={'Content-Disposition': f'attachment; filename="qwen-chat-{identifier}.json"'})


@app.post('/api/chats/{identifier}/files')
async def upload(identifier: str, files: list[UploadFile] = File(...)):
    get_chat(identifier)
    results = []
    for file in files:
        file_id = uuid.uuid4().hex
        name = Path(file.filename or 'file').name.replace('\x00', '') or 'file'
        stored_name = name.encode('utf-8')[:160].decode('utf-8', errors='ignore')
        path = DATA / 'uploads' / (file_id + '-' + stored_name)
        size = 0
        try:
            with path.open('wb') as target:
                while block := await file.read(1024 * 1024):
                    size += len(block)
                    if size > 100 * 1024 * 1024:
                        raise AppError('upload_too_large', f'{name}: максимальный размер одного вложения — 100 МБ.')
                    target.write(block)
            try:
                text, notice = await asyncio.to_thread(extract_file, path, name)
            except Exception as error:
                text, notice = '', 'Файл сохранён, но текст не извлечён: ' + str(error)
            if len(text) > 5_000_000:
                text = text[:5_000_000]
                notice += ' В поисковый индекс включены первые 5 млн символов. Оригинал целиком на диске; агент может обработать его терминалом.'
            store.execute('INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?)', (file_id, identifier, name, str(path), text,
                          file.content_type or mimetypes.guess_type(name)[0] or 'application/octet-stream', size, notice, time.time()))
            results.append({'id': file_id, 'name': name, 'size': size, 'notice': notice, 'characters': len(text),
                            'path': str(path.relative_to(ROOT))})
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            await file.close()
    return results


@app.get('/api/files/{identifier}')
async def download_file(identifier: str, preview: bool = False):
    row = store.one('SELECT * FROM files WHERE id=?', (identifier,))
    if not row:
        raise HTTPException(404)
    image_types = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp'}
    suffix = Path(row['name']).suffix.lower()
    if preview and suffix in image_types:
        return FileResponse(row['path'], media_type=image_types[suffix], content_disposition_type='inline')
    return FileResponse(row['path'], filename=row['name'])


@app.get('/api/artifacts/{name}')
async def artifact(name: str):
    path = (DATA / 'artifacts' / name).resolve()
    if path.parent != (DATA / 'artifacts').resolve() or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, filename=name)


class RunRequest(BaseModel):
    message: str = Field(default='', max_length=2_000_000)
    client_id: str | None = Field(default=None, max_length=100)
    files: list[str] = []
    model: str = 'qwen4-q4'
    profile: str = 'developer'
    context: int = Field(default=32768, ge=2048, le=131072)
    max_output: int = Field(default=2048, ge=128, le=16384)
    max_steps: int = Field(default=0, ge=0, le=10000)
    effort: Literal['off', 'low', 'high', 'xhigh'] = 'off'


@app.post('/api/chats/{identifier}/runs')
async def run(identifier: str, body: RunRequest):
    if not body.message.strip() and not body.files:
        raise AppError('empty_message', 'Напишите сообщение или прикрепите файл.')
    if body.max_output > body.context // 2:
        raise AppError('output_budget', 'Оставьте не менее половины контекста для вопроса и истории: уменьшите лимит ответа или увеличьте контекст.')
    engine.config(body.model)
    store.save_setting('max_output', body.max_output)
    store.save_setting('max_steps', body.max_steps)
    store.save_setting('effort', body.effort)
    return agent.start(identifier, body.model_dump())


@app.get('/api/runs/{identifier}/events')
async def events(identifier: str, after: int = 0):
    row = store.one('SELECT * FROM runs WHERE id=?', (identifier,))
    if not row:
        raise HTTPException(404)
    output = store.rows('SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT 1000', (identifier, after))
    for event in output:
        event['data'] = json.loads(event['data'])
    return {'run': row, 'events': output}


@app.post('/api/runs/{identifier}/stop')
async def stop_run(identifier: str):
    await agent.stop(identifier)
    return {'stopped': True}


@app.get('/api/chats/{identifier}/queue')
async def chat_queue(identifier: str):
    get_chat(identifier)
    rows = store.rows("SELECT id,status,created FROM runs WHERE chat_id=? AND status IN ('running','queued','steering') ORDER BY created", (identifier,))
    for row in rows:
        event = store.one("SELECT data FROM events WHERE run_id=? AND type='request' ORDER BY seq LIMIT 1", (row['id'],))
        row['message'] = json.loads(event['data']).get('message', '')[:300] if event else ''
    return {'items': rows}


@app.post('/api/runs/{identifier}/steer')
async def steer_run(identifier: str):
    row = store.one('SELECT * FROM runs WHERE id=?', (identifier,))
    if not row or row['status'] != 'queued':
        raise AppError('not_queued', 'Сообщение уже выполняется или завершено.')
    active = store.one("SELECT id FROM runs WHERE chat_id=? AND status='running' ORDER BY created LIMIT 1", (row['chat_id'],))
    if not active:
        raise AppError('no_active', 'Сейчас нет работающей задачи; сообщение будет выполнено по очереди.')
    store.execute("UPDATE runs SET status='steering' WHERE id=?", (identifier,))
    store.event(active['id'], 'notice', {'message': 'Новое указание будет применено после текущего шага.'})
    return {'accepted': True, 'run_id': active['id']}


class RetryOptions(BaseModel):
    model: str | None = None
    profile: str | None = None
    effort: Literal['off', 'low', 'high', 'xhigh'] | None = None
    context: int | None = Field(default=None, ge=2048, le=131072)
    max_output: int | None = Field(default=None, ge=128, le=16384)
    max_steps: int | None = Field(default=None, ge=0, le=10000)


@app.post('/api/runs/{identifier}/retry')
async def retry_run(identifier: str, options: RetryOptions | None = None):
    row = store.one('SELECT * FROM runs WHERE id=?', (identifier,))
    if not row:
        raise HTTPException(404)
    request = store.one("SELECT data FROM events WHERE run_id=? AND type='request' ORDER BY seq LIMIT 1", (identifier,))
    if not request:
        raise AppError('retry_unavailable', 'Не найдены параметры исходного запроса.')
    newest = store.one('SELECT id FROM runs WHERE chat_id=? ORDER BY created DESC LIMIT 1', (row['chat_id'],))
    if newest['id'] != identifier:
        raise AppError('retry_old', 'После этого запроса уже были новые сообщения. Для продолжения напишите новый вопрос.')
    body = json.loads(request['data'])
    try:
        previous_error = json.loads(row['error'] or '{}')
    except (ValueError, TypeError):
        previous_error = {}
    body['retry_error'] = previous_error.get('code', '')
    if 'failed to parse tool call arguments' in str(previous_error.get('detail', '')).lower():
        body['retry_error'] = 'tool_arguments'
    if options:
        body.update(options.model_dump(exclude_none=True))
    if body['max_output'] > body['context'] // 2:
        raise AppError('output_budget', 'Уменьшите лимит ответа или увеличьте контекст.')
    engine.config(body['model'])
    return agent.start(row['chat_id'], body, retry=True)


class SSHProfile(BaseModel):
    name: str
    host: str
    user: str = ''
    port: int = Field(default=22, ge=1, le=65535)
    identity: str = ''


@app.post('/api/settings/ssh')
async def save_ssh(body: SSHProfile):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,80}', body.name):
        raise AppError('ssh_name', 'Имя профиля: латинские буквы, цифры, точка, дефис или подчёркивание.')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:%-]*', body.host):
        raise AppError('ssh_host', 'Укажите DNS-имя, SSH-алиас или IP-адрес без параметров командной строки.')
    if body.user and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', body.user):
        raise AppError('ssh_user', 'Некорректное SSH-имя пользователя.')
    profiles = [p for p in store.setting('ssh_profiles', []) if p['name'] != body.name]
    profiles.append(body.model_dump())
    store.save_setting('ssh_profiles', profiles)
    return {'profiles': profiles}


@app.delete('/api/settings/ssh/{name}')
async def delete_ssh(name: str):
    profiles = [p for p in store.setting('ssh_profiles', []) if p['name'] != name]
    store.save_setting('ssh_profiles', profiles)
    return {'profiles': profiles}


@app.post('/api/chats/{identifier}/browser')
async def visible_browser(identifier: str):
    get_chat(identifier)
    async with toolkit.browser_lock:
        return await toolkit.browser({'action': 'show'}, identifier)


@app.get('/api/diagnostics')
async def diagnostics():
    return {'engine': engine.state, 'engine_alive': await engine.health(), 'active_runs': list(agent.tasks),
            'recent_errors': store.rows("SELECT id,chat_id,error,created FROM runs WHERE status IN ('error','interrupted') ORDER BY created DESC LIMIT 20"),
            'workspace': str(ROOT), 'logs': str(DATA / 'logs')}
