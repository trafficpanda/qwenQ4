'use strict';
const $ = id => document.getElementById(id);
const state = {chat: null, chats: [], files: [], pending: [], run: null, seq: 0, nodes: new Map(), tools: new Map(), context: null, booted: false, polling: false, offline: false};
let toastTimer;
function node(tag, text, cls) { const n = document.createElement(tag); if (text !== undefined) n.textContent = text; if (cls) n.className = cls; return n; }
function toast(text) { $('toast').textContent = text; $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 6000); }
function details(title, text) { $('details-title').textContent = title; $('details-content').textContent = typeof text === 'string' ? text : JSON.stringify(text, null, 2); $('details').showModal(); }
async function api(path, options = {}) {
  let response;
  try { response = await fetch(path, options.body instanceof FormData ? options : {...options, headers: {'Content-Type': 'application/json', ...options.headers}}); }
  catch { throw new Error('Оболочка недоступна. Проверьте запуск приложения. Сообщения и вложения остаются на диске.'); }
  const raw = await response.text();
  let data;
  try { data = raw ? JSON.parse(raw) : {}; }
  catch { throw new Error(`Сервер вернул неожиданный формат (${response.status}). Приложение остаётся открытым; подробности: ${raw.slice(0, 200)}`); }
  if (!response.ok) {
    const info = data.error || {message: data.detail || `Ошибка HTTP ${response.status}`};
    const error = new Error(typeof info.message === 'string' ? info.message : JSON.stringify(info.message));
    error.info = info; throw error;
  }
  return data;
}
const post = (path, body = {}) => api(path, {method: 'POST', body: JSON.stringify(body)});
function banner(message, error = false) { $('banner').textContent = message; $('banner').hidden = !message; $('banner').style.background = error ? '#3e2930' : '#273143'; }
function busy(value) { $('send').hidden = false; $('stop').hidden = !value; $('run-status').hidden = !value; if (!value) $('run-elapsed').textContent = ''; }
function status(text) { $('run-status-text').textContent = text; }
function toolStatus(name) {
  return ({files: 'Работаю с файлами…', shell: 'Выполняю команду…', browser: 'Работаю в браузере…',
    http_request: 'Получаю данные…', write_document: 'Создаю документ…', project_memory: 'Проверяю сведения о проекте…',
    memory_search: 'Проверяю историю…', enable_tools: 'Подготавливаю инструменты…', ssh: 'Работаю с сервером…',
    computer: 'Выполняю действие на компьютере…'})[name] || 'Выполняю действие…';
}
function profileNote() {
  const value = $('profile').value;
  $('permission-note').textContent = value === 'assistant' ? 'Общение и рассуждения · чтение вложений' : 'Все инструменты · подключение по задаче';
}
function formatBytes(n) { return n < 1024 ? `${n} Б` : n < 1024 ** 2 ? `${(n / 1024).toFixed(1)} КБ` : `${(n / 1024 ** 2).toFixed(1)} МБ`; }
function markdown(target, text) {
  target.replaceChildren();
  const pieces = text.split('```');
  pieces.forEach((piece, index) => {
    if (index % 2) {
      const newline = piece.indexOf('\n');
      const lang = newline >= 0 ? piece.slice(0, newline).trim() : '';
      const code = newline >= 0 ? piece.slice(newline + 1).replace(/\n$/, '') : piece;
      const pre = node('pre'); const head = node('div', undefined, 'code-head');
      head.append(node('span', lang || 'код'));
      const copy = node('button', 'Копировать', 'quiet small'); copy.onclick = async () => { try { await navigator.clipboard.writeText(code); copy.textContent = 'Скопировано'; } catch { toast('Не удалось скопировать. Выделите текст вручную.'); } };
      head.append(copy); pre.append(head, node('code', code)); target.append(pre);
    } else {
      for (const paragraph of piece.split(/\n\n+/)) {
        if (!paragraph) continue;
        const heading = paragraph.match(/^#{1,4}\s+(.+)$/);
        const element = node(heading ? 'h3' : 'p');
        const value = heading ? heading[1] : paragraph;
        const pattern = /\*\*([^*]+)\*\*|`([^`]+)`|\[([^\]]+)\]\(((?:https?:\/\/|\/api\/(?:artifacts|files|messages)\/)[^)]+)\)/g;
        let last = 0;
        for (const match of value.matchAll(pattern)) {
          element.append(document.createTextNode(value.slice(last, match.index)));
          if (match[1]) element.append(node('strong', match[1]));
          else if (match[2]) element.append(node('code', match[2]));
          else { const link = node('a', match[3]); link.href = match[4]; link.target = '_blank'; link.rel = 'noopener noreferrer'; element.append(link); }
          last = match.index + match[0].length;
        }
        element.append(document.createTextNode(value.slice(last))); target.append(element);
      }
    }
  });
}
function fileLink(file) {
  const link = node('a', `▤ ${file.name}`, 'file-link'); link.href = `/api/files/${file.id}`; link.target = '_blank'; link.rel = 'noopener'; return link;
}
function renderMessage(message) {
  if (message.role === 'tool') return;
  state.documentMessages ||= new Set();
  if (message.extra?.document || state.documentMessages.has(message.id)) {
    state.documentMessages.add(message.id);
    state.nodes.get(message.id)?.wrapper.remove();
    state.nodes.delete(message.id);
    return;
  }
  let entry = state.nodes.get(message.id);
  if (!entry) {
    $('messages').querySelector('.welcome')?.remove();
    const wrapper = node('article', undefined, `message ${message.role}`);
    wrapper.dataset.messageId = message.id;
    if (message.role === 'assistant') wrapper.append(node('div', 'Qwen', 'message-label'));
    const body = node('div', undefined, 'message-body'); const files = node('div'); const meta = node('div', undefined, 'message-meta');
    wrapper.append(body, files, meta); $('messages').append(wrapper);
    entry = {wrapper, body, files, meta, content: '', extra: {}}; state.nodes.set(message.id, entry);
  }
  entry.content = message.content ?? entry.content; entry.extra = message.extra || entry.extra;
  entry.wrapper.hidden = !!(entry.extra.recovery || entry.extra.process || entry.extra.tool_calls?.length);
  if ((entry.extra.process || entry.extra.tool_calls?.length) && entry.content.trim()) addActivity('Ход работы', 'Сопровождение шага', entry.content, `process-${message.id}`);
  if (!entry.expanded && entry.content.length > 24000) {
    markdown(entry.body, entry.content.slice(0, 12000) + '\n\n… Большой ответ: полная версия доступна в файлах и результатах. …\n\n' + entry.content.slice(-4000));
  } else markdown(entry.body, entry.content);
  entry.files.replaceChildren();
  if (!entry.expanded && (entry.extra.full_message_url || entry.content.length > 24000)) {
    const expand = node('button', 'Показать весь текст', 'file-link');
    expand.onclick = async () => {
      expand.disabled = true;
      try {
        if (entry.extra.full_message_url) {
          const response = await fetch(entry.extra.full_message_url);
          if (!response.ok) throw new Error('Не удалось загрузить полный текст');
          entry.content = await response.text();
        }
        entry.expanded = true;
        renderMessage({id: message.id, role: message.role, content: entry.content, extra: entry.extra});
      } catch (error) { toast(error.message); expand.disabled = false; }
    };
    entry.files.append(expand);
  }
  if (entry.extra.full_message_url) { const link = node('a', '↓ Полное сообщение', 'file-link'); link.href = entry.extra.full_message_url; link.target = '_blank'; entry.files.append(link); }
  for (const id of entry.extra.files || []) { const file = state.files.find(f => f.id === id); if (file) entry.files.append(fileLink(file)); }
  const metrics = entry.extra.metrics;
  const effortLabels = {off: '', low: 'Light', high: 'Standard', xhigh: 'Deep'};
  entry.meta.textContent = [entry.extra.status === 'streaming' ? 'Пишет…' : entry.extra.status === 'error' ? 'Ответ прерван ошибкой' : entry.extra.status === 'cancelled' ? 'Остановлено' : '', effortLabels[metrics?.effort], metrics?.seconds ? `${metrics.seconds} с` : ''].filter(Boolean).join(' · ');
  entry.meta.title = metrics?.run_first_text_seconds != null ? `Первый текст через ${metrics.run_first_text_seconds} с от отправки запроса` : '';
  entry.wrapper.className = `message ${message.role} ${entry.extra.status || ''}`;
}
function scrollBottom(force = false) { const el = $('messages'); if (force || el.scrollHeight - el.scrollTop - el.clientHeight < 250) el.scrollTop = el.scrollHeight; }
function welcome() {
  const box = node('div', undefined, 'welcome'); box.append(node('h2', 'Чем могу помочь?')); $('messages').replaceChildren(box);
}
async function refreshChats() {
  state.chats = await api('/api/chats'); $('chat-count').textContent = state.chats.length; $('chats').replaceChildren();
  for (const chat of state.chats) {
    const row = node('div', undefined, `chat-item ${state.chat === chat.id ? 'active' : ''}`);
    const select = node('button', chat.title); select.onclick = () => selectChat(chat.id); select.title = chat.title;
    const del = node('button', '×', 'icon delete'); del.title = 'Удалить чат';
    del.onclick = async () => { if (!confirm(`Удалить чат «${chat.title}» вместе с его вложениями?`)) return; try { await api(`/api/chats/${chat.id}`, {method: 'DELETE'}); if (state.chat === chat.id) await newChat(); else await refreshChats(); } catch (e) { toast(e.message); } };
    row.append(select, del); $('chats').append(row);
  }
}
async function newChat() {
  try {
    const chat = await post('/api/chats', {profile: 'developer'});
    await refreshChats(); await selectChat(chat.id);
  } catch (e) { toast(e.message); }
}
async function selectChat(id) {
  if (state.chat) { localStorage.setItem(`qwen-draft-${state.chat}`, $('prompt').value); localStorage.setItem(`qwen-pending-${state.chat}`, JSON.stringify(state.pending.map(f => f.id))); }
  try {
    const chat = await api(`/api/chats/${id}?view=1`);
    state.chat = id; state.seq = 0; state.run = null; state.nodes.clear(); state.tools.clear(); state.documentMessages = new Set(); state.documentCalls = new Set(); state.files = chat.files; state.pending = [];
    try { const ids = JSON.parse(localStorage.getItem(`qwen-pending-${id}`) || '[]'); state.pending = state.files.filter(f => ids.includes(f.id)); } catch {}
    state.context = null; $('context-meter').textContent = 'История хранится на диске';
    $('messages').replaceChildren(); $('activity').replaceChildren(); $('activity-count').textContent = '0'; $('run-error').hidden = true;
    $('chat-title').textContent = chat.title; $('profile').value = ['operator', 'researcher'].includes(chat.profile) ? 'developer' : (chat.profile || 'developer'); profileNote();
    $('prompt').value = localStorage.getItem(`qwen-draft-${id}`) || ''; localStorage.setItem('qwen-chat', id); location.hash = id;
    if (!chat.messages.length) welcome(); else chat.messages.slice(-150).forEach(renderMessage);
    installHistoryPager(chat);
    renderFiles(); renderAttachments();
    if (chat.summary) addActivity('Память', 'Ранние сообщения свёрнуты в сводку. Полная история сохранена.', chat.summary);
    const active = chat.runs.find(r => r.status === 'running') || [...chat.runs].reverse().find(r => r.status === 'queued');
    renderDownloads(chat.downloads || []);
    await refreshQueue();
    const latest = chat.runs[0];
    if (active) { state.run = active.id; state.runStarted = active.created * 1000; busy(true); status('Восстанавливаю выполняющуюся задачу…'); }
    else { busy(false); if (latest && ['error', 'interrupted', 'cancelled'].includes(latest.status)) showError(parseRunError(latest), latest.id); }
    // Display past tool results without replaying assistant deltas.
    for (const message of chat.messages.filter(m => m.role === 'tool').slice(-20)) {
      let result; try { result = JSON.parse(message.content); } catch { result = message.content; }
      toolResult(message.extra.name || 'Инструмент', result, message.extra.tool_call_id);
    }
    await refreshChats(); scrollBottom(true); $('sidebar').classList.remove('open');
  } catch (e) { toast(e.message); }
}
function parseRunError(run) { if (run.status === 'cancelled') return {code: 'cancelled', message: 'Задача остановлена. Готовые файлы и результаты сохранены; можно продолжить с учётом выполненного.'}; try { return JSON.parse(run.error); } catch { return {message: run.error || 'Запрос прерван.'}; } }
function renderFiles() {
  $('file-count').textContent = state.files.length; $('file-list').replaceChildren();
  if (!state.files.length) $('file-list').append(node('p', 'Прикрепите файлы кнопкой ＋ рядом с сообщением.', 'empty-activity'));
  for (const file of state.files) {
    const card = node('div', undefined, 'file-card'); const link = node('a', file.name); link.href = `/api/files/${file.id}`; link.target = '_blank';
    card.append(link, node('small', formatBytes(file.size)));
    if (/\.(png|jpe?g|gif|webp)$/i.test(file.name)) { const image = node('img'); image.src = `/api/files/${file.id}?preview=true`; image.alt = file.name; image.style.width = '100%'; image.style.borderRadius = '6px'; image.style.marginTop = '8px'; card.append(image); }
    if (file.notice) card.append(node('p', file.notice, 'notice'));
    const use = node('button', 'Добавить к вопросу', 'quiet small'); use.onclick = () => { if (!state.pending.some(f => f.id === file.id)) state.pending.push(file); renderAttachments(); }; card.append(use);
    $('file-list').append(card);
  }
}
function renderAttachments() {
  if (state.chat) localStorage.setItem(`qwen-pending-${state.chat}`, JSON.stringify(state.pending.map(f => f.id)));
  $('attachments').replaceChildren();
  for (const file of state.pending) {
    const chip = node('span', undefined, 'chip'); chip.append(node('span', `▤ ${file.name}`), node('small', formatBytes(file.size)));
    const remove = node('button', '×'); remove.onclick = () => { state.pending = state.pending.filter(f => f.id !== file.id); renderAttachments(); }; chip.append(remove); $('attachments').append(chip);
  }
}
async function uploadFiles(files) {
  if (!files.length) return;
  if (!state.chat) await newChat();
  const chatId = state.chat;
  const form = new FormData();
  for (const file of files) { if (file.size > 100 * 1024 ** 2) { toast(`${file.name}: лимит 100 МБ на файл.`); return; } form.append('files', file); }
  $('attach').disabled = true; toast('Загружаю и извлекаю текст файлов…');
  try {
    const uploaded = await api(`/api/chats/${chatId}/files`, {method: 'POST', body: form});
    if (state.chat === chatId) { state.pending.push(...uploaded); const chat = await api(`/api/chats/${chatId}?view=1`); state.files = chat.files; renderAttachments(); renderFiles(); }
    toast(`Готово: ${uploaded.length} файлов. ${uploaded.some(f => f.notice) ? 'У некоторых файлов есть примечания в панели «Файлы».' : ''}`);
  } catch (e) { toast(e.message); }
  finally { $('attach').disabled = false; $('file-input').value = ''; }
}
async function send() {
  if ($('send').disabled) return;
  const wasRunning = state.run;
  const text = $('prompt').value;
  if (!text.trim() && !state.pending.length) return;
  if (!state.chat) await newChat();
  $('send').disabled = true;
  try {
    const request = {message: text, files: state.pending.map(f => f.id), model: $('model').value, profile: $('profile').value,
      context: Number($('context').value), max_output: Number($('max-output').value), max_steps: Number($('max-steps').value), effort: $('effort').value};
    const fingerprint = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(request))))).map(x => x.toString(16).padStart(2, '0')).join('');
    const submissionKey = `qwen-submission-${state.chat}`;
    let pendingSubmission;
    try { pendingSubmission = JSON.parse(localStorage.getItem(submissionKey) || 'null'); } catch {}
    request.client_id = pendingSubmission?.fingerprint === fingerprint ? pendingSubmission.id : crypto.randomUUID();
    try { localStorage.setItem(submissionKey, JSON.stringify({fingerprint, id: request.client_id})); } catch {}
    const run = await post(`/api/chats/${state.chat}/runs`, request);
    localStorage.removeItem(submissionKey);
    if (wasRunning) {
      $('prompt').value = ''; localStorage.removeItem(`qwen-draft-${state.chat}`); state.pending = []; renderAttachments();
      await refreshQueue(); toast('Сообщение добавлено в очередь.'); return;
    }
    state.run = run.id; state.runStarted = Date.now(); state.seq = 0; busy(true); status('Запрос поставлен в очередь…');
    $('prompt').value = ''; $('prompt').style.height = ''; localStorage.removeItem(`qwen-draft-${state.chat}`); state.pending = []; renderAttachments();
    const chat = await api(`/api/chats/${state.chat}?view=1`);
    state.files = chat.files; for (const message of chat.messages) renderMessage(message);
    state.run = run.id; state.seq = 0; $('run-error').hidden = true; busy(true); status('Запрос поставлен в очередь…');
    await refreshChats(); scrollBottom(true);
  } catch (e) { showError(e.info || {message: e.message}); }
  finally { $('send').disabled = false; }
}
function installHistoryPager(chat) {
  $('older-history')?.remove();
  let before = chat.older_before;
  if (!before) return;
  const chatId = state.chat;
  const button = node('button', 'Показать предыдущие сообщения', 'quiet'); button.id = 'older-history'; $('messages').prepend(button);
  button.onclick = async () => {
    button.disabled = true;
    try {
      const page = await api(`/api/chats/${chatId}/messages?before=${before}&limit=100`);
      if (state.chat !== chatId) return;
      for (const message of [...page.messages].reverse()) {
        renderMessage(message);
        const wrapper = state.nodes.get(message.id)?.wrapper;
        if (wrapper) button.after(wrapper);
      }
      before = page.older_before;
      if (!before) button.remove();
    } catch(e) { toast(e.message); }
    finally { button.disabled = false; }
  };
}
function renderDownloads(items, append = false) {
  if (!append) $('downloads').replaceChildren();
  for (const item of items) {
    if (!item.url?.startsWith('/api/artifacts/')) continue;
    const existing = [...$('downloads').querySelectorAll('a')].find(a => a.getAttribute('href') === item.url);
    if (existing) { existing.textContent = `↓ ${item.name || 'Скачать результат'}`; continue; }
    const link = node('a', `↓ ${item.name || 'Скачать результат'}`, 'file-link'); link.href = item.url; link.target = '_blank'; $('downloads').append(link);
  }
  $('downloads-panel').hidden = !$('downloads').children.length;
}
let refreshingQueue = false;
async function refreshQueue() {
  if (!state.chat || refreshingQueue) return;
  refreshingQueue = true;
  const chatId = state.chat;
  try {
    const data = await api(`/api/chats/${chatId}/queue`);
    if (chatId !== state.chat) return;
    $('queue').replaceChildren();
    const active = data.items.find(x => x.status === 'running');
    for (const item of data.items.filter(x => x.status !== 'running')) {
      const row = node('div', undefined, 'queue-item'); row.append(node('span', `${item.status === 'steering' ? 'В текущую задачу' : 'В очереди'}: ${item.message}`));
      if (active && item.status === 'queued') {
        const push = node('button', 'В текущую задачу', 'quiet'); push.onclick = async () => { try { await post(`/api/runs/${item.id}/steer`); await refreshQueue(); } catch(e) { toast(e.message); } }; row.append(push);
      }
      const cancel = node('button', '×', 'quiet'); cancel.title = 'Убрать из очереди'; cancel.onclick = async () => { try { await post(`/api/runs/${item.id}/stop`); await refreshQueue(); } catch(e) { toast(e.message); } }; row.append(cancel); $('queue').append(row);
    }
    if (!state.run) {
      const next = active || data.items.find(x => x.status === 'queued');
      if (next) { state.run = next.id; state.seq = 0; state.runStarted = next.created * 1000; busy(true); }
    }
  } catch(e) { /* Connection errors are shown by the main status poll. */ }
  finally { refreshingQueue = false; }
}
function addActivity(kind, summary, full, key) {
  $('activity').querySelector('.empty-activity')?.remove();
  let item = key ? state.tools.get(key) : null;
  if (!item) { item = node('div', undefined, 'activity-item'); $('activity').append(item); if (key) state.tools.set(key, item); }
  item.replaceChildren(node('div', kind, 'kind'));
  const detail = node('details'); detail.append(node('summary', summary || 'Подробности'), node('pre', typeof full === 'string' ? full : JSON.stringify(full, null, 2))); item.append(detail);
  $('activity-count').textContent = $('activity').children.length;
  $('activity').scrollTop = $('activity').scrollHeight;
  return item;
}
function toolResult(name, result, id) {
  const error = result?.error || (result?.exit_code && result.exit_code !== 0);
  const item = addActivity(`${error ? '⚠' : '✓'} ${name}`, error ? String(result.error || `Код завершения ${result.exit_code}`) : result?.url || result?.saved || result?.exported || 'Результат получен', result, id);
  item.classList.toggle('error', !!error);
  if (result?.artifact) { const link = node('a', 'Открыть полный результат'); link.href = result.artifact; link.target = '_blank'; item.append(link); }
  if (result?.image?.startsWith('/api/artifacts/')) { const image = node('img'); image.src = result.image; image.alt = 'Снимок инструмента'; item.append(image); }
}
function showError(error, runId) {
  const legacyLimit = ['checkpoint', 'step_limit'].includes(error?.code) && Number($('max-steps').value) === 0;
  const box = $('run-error'); box.replaceChildren(node('strong', legacyLimit ? 'Предыдущий запуск остановился по старому ограничению. Оно снято: продолжение сохранённой задачи теперь идёт с промежуточными отчётами.' : (error?.message || 'Неизвестная ошибка'))); box.hidden = false;
  if (error?.detail) { const detail = node('details'); detail.append(node('summary', 'Технические подробности'), node('pre', error.detail, 'error-detail')); box.append(detail); }
  if (runId) {
    const retry = node('button', legacyLimit || error?.code === 'cancelled' ? 'Продолжить задачу' : 'Повторить запрос', 'secondary'); retry.onclick = async () => { try { const run = await post(`/api/runs/${runId}/retry`, {model: $('model').value, profile: $('profile').value, effort: $('effort').value, context: Number($('context').value), max_output: Number($('max-output').value), max_steps: Number($('max-steps').value)}); state.run = run.id; state.runStarted = Date.now(); state.seq = 0; box.hidden = true; busy(true); status('Повторяю запрос…'); } catch (e) { toast(e.message); } }; box.append(retry);
  }
  const log = node('button', 'Диагностика', 'quiet'); log.onclick = showDiagnostics; box.append(log);
}
async function pollRun() {
  if (!state.run || state.polling) return;
  state.polling = true; const runId = state.run; const chatId = state.chat;
  if (state.documentRun !== runId) { state.documentRun = runId; state.documentCalls = new Set(); }
  try {
    const response = await api(`/api/runs/${runId}/events?after=${state.seq}`);
    if (state.run !== runId || state.chat !== chatId) return;
    state.runStarted = response.run.created * 1000;
    for (const event of response.events) {
      state.seq = event.seq; const data = event.data;
      if (event.type === 'user_message') renderMessage(data);
      if (event.type === 'artifact') renderDownloads([data], true);
      if (event.type === 'status') status(data.message);
      if (event.type === 'assistant_start' && !data.file_result && (data.document || state.documentCalls?.size)) (state.documentMessages ||= new Set()).add(data.message_id);
      if (event.type === 'assistant_start') renderMessage({id: data.message_id, role: 'assistant', content: '', extra: {status: 'streaming'}});
      if (event.type === 'delta' && !data.file_result && (data.document || state.documentMessages?.has(data.message_id) || state.documentCalls?.size)) { (state.documentMessages ||= new Set()).add(data.message_id); continue; }
      if (event.type === 'delta') { const entry = state.nodes.get(data.message_id); renderMessage({id: data.message_id, role: 'assistant', content: (entry?.content || '') + data.text, extra: {status: 'streaming'}}); status('Пишет ответ…'); scrollBottom(); }
      if (event.type === 'assistant_done') { const entry = state.nodes.get(data.message_id); if (data.extra?.document) (state.documentMessages ||= new Set()).add(data.message_id); if (data.extra?.file_result) state.documentMessages?.delete(data.message_id); if (entry) renderMessage({id: data.message_id, role: 'assistant', content: entry.content, extra: data.extra}); }
      if (event.type === 'context') {
        state.context = data; $('context-meter').textContent = `${data.exact ? '' : '≈ '}${data.tokens.toLocaleString('ru')} / ${data.context.toLocaleString('ru')} токенов · ${data.reserved_output} на ответ`;
      }
      if (event.type === 'compacted') addActivity('Память', 'Ранняя история сжата, оригиналы сохранены', data.summary);
      if (event.type === 'reasoning') status('Рассуждает…');
      if (event.type === 'progress') {
        const done = data.n_processed ?? data.processed; const total = data.n_prompt_tokens ?? data.total;
        if (done !== undefined) status(`Обрабатываю контекст: ${done}${total ? ` / ${total}` : ''} токенов`);
      }
      if (event.type === 'document_progress') status(`Создаю файл ${data.name} · ${Number(data.bytes).toLocaleString('ru')} байт`);
      if (event.type === 'tool_start' && data.name === 'write_document') (state.documentCalls ||= new Set()).add(data.call_id);
      if (event.type === 'tool_result') state.documentCalls?.delete(data.call_id);
      if (event.type === 'tool_start') { status(toolStatus(data.name)); addActivity(`◌ ${data.name}`, 'Выполняется…', data.arguments, data.call_id); }
      if (event.type === 'tool_result') toolResult(data.name, data.result, data.call_id);
      if (event.type === 'notice') { toast(data.message); addActivity('Ограничение', data.message, data.message); }
      if (event.type === 'error') showError(data, runId);
      if (event.type === 'cancelled') toast(data.message);
    }
    if (!['queued', 'running', 'steering'].includes(response.run.status) && response.events.length < 1000) {
      state.run = null; state.documentCalls?.clear(); busy(false);
      if (['error', 'interrupted', 'cancelled'].includes(response.run.status)) showError(parseRunError(response.run), runId);
      const chat = await api(`/api/chats/${chatId}?view=1`);
      if (state.chat === chatId) { chat.messages.slice(-150).forEach(renderMessage); renderDownloads(chat.downloads || []); $('chat-title').textContent = chat.title; }
      await refreshChats(); await refreshQueue(); scrollBottom();
    }
    if (state.offline) { banner(''); state.offline = false; }
  } catch (e) { state.offline = true; banner(e.message + ' Проверка подключения продолжается автоматически.', true); }
  finally { state.polling = false; }
}
async function refreshState() {
  try {
    const data = await api('/api/state'); const engine = data.engine;
    if (!state.booted) {
      $('model').replaceChildren(...data.models.map(m => { const option = node('option', m.id === 'qwen4-q4' ? 'Qwen4 · Q4' : 'Qwen4 · Q8'); option.value = m.id; option.title = m.description; option.disabled = !m.installed; return option; }));
      const preferred = localStorage.getItem('qwen-model') || data.settings.model;
      $('model').value = data.models.some(m => m.id === preferred && m.installed) ? preferred : data.models.find(m => m.installed)?.id;
      $('context').value = localStorage.getItem('qwen-context') || String(data.settings.context);
      $('profile').replaceChildren(...Object.entries(data.profiles).map(([id, p]) => { const option = node('option', p.name); option.value = id; option.title = p.description; return option; }));
      $('profile').value = 'developer'; $('max-output').value = localStorage.getItem('qwen-max-output') || data.settings.max_output;
      $('max-steps').value = localStorage.getItem('qwen-unlimited-migrated') ? (localStorage.getItem('qwen-max-steps') || data.settings.max_steps) : '0'; localStorage.setItem('qwen-unlimited-migrated', '1'); localStorage.setItem('qwen-max-steps', $('max-steps').value); profileNote();
      const savedEffort = localStorage.getItem('qwen-effort') || data.settings.effort || 'off';
      $('effort').value = ['off', 'low', 'high', 'xhigh'].includes(savedEffort) ? savedEffort : 'off';
      $('workspace-path').textContent = data.workspace; $('data-path').textContent = data.data_path;
      $('limits').replaceChildren(...[
        'Контекст по умолчанию: 32 768 токенов; выбирается от 8 192 до 131 072. Большие значения могут не поместиться в память Mac.',
        'Ответ по умолчанию: 2 048 токенов; настраивается до 16 384 и не более половины контекста.',
        'Число шагов по умолчанию не ограничено (0). Остановка — кнопкой ■. Новые сообщения можно отправлять в очередь.',
        'Команда терминала: 180 секунд по умолчанию, до 900. Полный вывод сохраняется до 10 МБ; в модель передаётся превью до 24 000 байт.',
        'Вложение: до 100 МБ. Для поиска индексируются первые 5 млн символов; оригинал сохраняется целиком.',
        'Чтение файла: до 300 строк и 40 000 символов за вызов. HTTP: до 10 МБ; в модель передаётся до 30 000 символов, остальное — в артефакте.',
      ].map(text => node('li', text)));
      state.booted = true;
    }
    const phaseLabels = {ready: 'Готова', loading: 'Загрузка модели…', queued: 'Ожидание переключения…', error: 'Ошибка загрузки', offline: 'Модель не загружена'};
    const label = data.models.find(m => m.id === engine.model)?.name || '';
    $('engine-status').replaceChildren(node('i'), document.createTextNode(`${phaseLabels[engine.phase] || engine.phase}${label ? ` · ${label}` : ''}`));
    $('engine-status').className = engine.phase;
    $('engine-status').title = $('engine-status').textContent;
    const activeSelection = engine.phase === 'queued' ? engine.requested : engine.model;
    if (activeSelection && data.models.some(m => m.id === activeSelection)) $('model').value = activeSelection;
    $('load-model').disabled = ['loading', 'queued'].includes(engine.phase);
    $('load-model').textContent = engine.phase === 'loading' ? 'Загружается…' : 'Загрузить модель';
    $('unload-model').disabled = engine.phase !== 'ready' || engine.busy;
    if (engine.phase === 'loading' || engine.phase === 'queued') banner('');
    else if (engine.error) banner(engine.error.message, true);
    else if (!state.offline) banner('');
    const selected = data.models.find(m => m.id === $('model').value); $('model-note').textContent = selected?.description || '';
    renderSSH(data.ssh_profiles);
  } catch (e) { banner(e.message + ' Страница не закрывается; повторяю подключение.', true); }
}
async function loadModel() {
  try {
    localStorage.setItem('qwen-model', $('model').value); localStorage.setItem('qwen-context', $('context').value);
    await post('/api/models/select', {model: $('model').value, context: Number($('context').value)}); await refreshState();
  } catch (e) { toast(e.message); }
}
function renderSSH(profiles) {
  $('ssh-list').replaceChildren();
  for (const profile of profiles) {
    const row = node('div', undefined, 'chip'); row.append(node('span', `${profile.name} · ${profile.user ? profile.user + '@' : ''}${profile.host}:${profile.port}`));
    const button = node('button', '×'); button.type = 'button'; button.onclick = async () => { try { await api(`/api/settings/ssh/${encodeURIComponent(profile.name)}`, {method: 'DELETE'}); await refreshState(); } catch (e) { toast(e.message); } }; row.append(button); $('ssh-list').append(row);
  }
}
async function showDiagnostics() { try { details('Диагностика', await api('/api/diagnostics')); } catch (e) { toast(e.message); } }
$('new-chat').onclick = newChat;
$('send').onclick = send;
$('prompt').onkeydown = event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); send(); } };
$('prompt').oninput = () => { if (state.chat) localStorage.setItem(`qwen-draft-${state.chat}`, $('prompt').value); $('prompt').style.height = 'auto'; $('prompt').style.height = Math.min($('prompt').scrollHeight, 240) + 'px'; };
$('stop').onclick = async () => { try { if (state.run) await post(`/api/runs/${state.run}/stop`); } catch (e) { toast(e.message); } };
$('attach').onclick = () => $('file-input').click();
$('file-input').onchange = () => uploadFiles([...$('file-input').files]);
$('files-button').onclick = () => $('files-panel').hidden = !$('files-panel').hidden;
$('close-files').onclick = () => $('files-panel').hidden = true;
$('profile').onchange = async () => {
  profileNote();
  if (!state.chat) return;
  try { await api(`/api/chats/${state.chat}/profile`, {method: 'PATCH', body: JSON.stringify({profile: $('profile').value})}); }
  catch (e) { toast(e.message); const chat = await api(`/api/chats/${state.chat}?view=1`); $('profile').value = chat.profile; profileNote(); }
};
$('load-model').onclick = loadModel;
$('unload-model').onclick = async () => {
  try { await post('/api/models/unload'); await refreshState(); toast('Модель выгружена. Для запуска нажми «Загрузить модель».'); }
  catch (e) { toast(e.message); }
};
$('model').onchange = () => { localStorage.setItem('qwen-model', $('model').value); loadModel(); };
$('context').onchange = () => localStorage.setItem('qwen-context', $('context').value);
$('effort').onchange = () => localStorage.setItem('qwen-effort', $('effort').value);
$('settings-button').onclick = () => $('settings').showModal();
$('more-button').onclick = () => $('chat-menu').hidden = !$('chat-menu').hidden;
$('activity-button').onclick = () => { $('chat-menu').hidden = true; $('activity-dialog').showModal(); };
document.addEventListener('click', event => { if (!event.target.closest('.header-actions')) $('chat-menu').hidden = true; });
for (const name of ['rename-chat', 'export-chat', 'files-button']) $(name).addEventListener('click', () => $('chat-menu').hidden = true);
function applyTheme() {
  const selected = localStorage.getItem('qwen-theme') || 'dark'; $('theme').value = selected;
  document.body.dataset.theme = selected === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : selected;
}
$('theme').onchange = () => { localStorage.setItem('qwen-theme', $('theme').value); applyTheme(); };
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', applyTheme);
applyTheme();
$('max-output').onchange = () => localStorage.setItem('qwen-max-output', $('max-output').value);
$('max-steps').onchange = () => localStorage.setItem('qwen-max-steps', $('max-steps').value);
$('diagnostics').onclick = showDiagnostics;
$('model-log').onclick = async () => { try { details('Журнал модели', (await api('/api/models/log')).text); } catch (e) { toast(e.message); } };
$('export-chat').onclick = () => { if (state.chat) window.open(`/api/chats/${state.chat}/export`, '_blank'); };
$('rename-chat').onclick = async () => { if (!state.chat) return; const title = prompt('Название чата', $('chat-title').textContent); if (!title?.trim()) return; try { await api(`/api/chats/${state.chat}`, {method: 'PATCH', body: JSON.stringify({title})}); $('chat-title').textContent = title; await refreshChats(); } catch (e) { toast(e.message); } };
$('toggle-sidebar').onclick = () => $('sidebar').classList.toggle('open');
$('open-browser').onclick = async () => { try { if (!state.chat) await newChat(); toast('Открываю отдельное окно браузера агента…'); await post(`/api/chats/${state.chat}/browser`); toast('Браузер открыт. Можно войти на нужный сайт вручную; затем поручить агенту работу с ним.'); } catch (e) { toast(e.message); } };
$('ssh-form').onsubmit = async event => { event.preventDefault(); const data = Object.fromEntries(new FormData(event.target)); data.port = Number(data.port); try { await post('/api/settings/ssh', data); toast('SSH-профиль сохранён.'); await refreshState(); } catch (e) { toast(e.message); } };
document.addEventListener('dragover', event => { if (event.dataTransfer?.types.includes('Files')) event.preventDefault(); });
document.addEventListener('drop', event => { if (event.dataTransfer?.files.length) { event.preventDefault(); uploadFiles([...event.dataTransfer.files]); } });
window.addEventListener('unhandledrejection', event => { event.preventDefault(); toast(event.reason?.message || 'Непредвиденная ошибка. История сохранена.'); });
window.addEventListener('hashchange', () => {
  const id = location.hash.slice(1);
  if (state.booted && id && id !== state.chat) selectChat(id);
});
async function boot() {
  await refreshState(); if (!state.booted) { setTimeout(boot, 3000); return; }
  try { await refreshChats(); const requested = location.hash.slice(1) || localStorage.getItem('qwen-chat'); if (state.chats.some(c => c.id === requested)) await selectChat(requested); else if (state.chats.length) await selectChat(state.chats[0].id); else await newChat(); }
  catch (e) { banner(e.message, true); }
  setInterval(refreshQueue, 1500);
  setInterval(refreshState, 3000); setInterval(pollRun, 700);
  setInterval(() => { if (state.run && state.runStarted) $('run-elapsed').textContent = `· ${Math.max(0, Math.floor((Date.now() - state.runStarted) / 1000))} с`; }, 500);
}
boot();


// A running tab retains its JavaScript even when server files are updated.
async function checkUIUpdate() {
  try {
    const response = await fetch('/static/app.js', {method:'HEAD', cache:'no-store'});
    const version = response.headers.get('etag');
    if (!response.ok || !version) return;
    if (state.uiVersion && state.uiVersion !== version && !$('update-ui')) {
      const button = node('button', 'Обновить интерфейс', 'quiet'); button.id = 'update-ui';
      button.title = 'Доступна новая версия. Выполняющаяся задача продолжится после обновления страницы.';
      button.onclick = () => {
        if (state.chat) {
          localStorage.setItem(`qwen-draft-${state.chat}`, $('prompt').value);
          localStorage.setItem(`qwen-pending-${state.chat}`, JSON.stringify(state.pending.map(file=>file.id)));
        }
        location.reload();
      };
      document.querySelector('.header-actions').prepend(button);
    }
    state.uiVersion ||= version;
  } catch {}
}
checkUIUpdate();
setInterval(checkUIUpdate, 60000);
