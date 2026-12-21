import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
from runtime_config import load_environment
load_environment(ROOT / '.env')
DATA = Path(os.environ.get('QWEN_DATA_DIR', str(BASE / 'data'))).expanduser().resolve()
DATA.mkdir(exist_ok=True)
DATA.chmod(0o700)
for name in ('uploads', 'artifacts', 'logs', 'browser'):
    (DATA / name).mkdir(exist_ok=True)


class Store:
    def __init__(self, path=DATA / 'workbench.sqlite3', recover=False):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY,title TEXT,created REAL,updated REAL,
          summary TEXT DEFAULT '',summary_until INTEGER DEFAULT 0,profile TEXT DEFAULT 'assistant');
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT,chat_id TEXT,
          role TEXT,content TEXT,extra TEXT DEFAULT '{}',created REAL);
        CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY,chat_id TEXT,name TEXT,path TEXT,
          text TEXT,mime TEXT,size INTEGER,notice TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,chat_id TEXT,status TEXT,model TEXT,
          profile TEXT,error TEXT,created REAL,updated REAL,context_info TEXT DEFAULT '{}');
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,run_id TEXT,
          type TEXT,data TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
        CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id,id);
        CREATE INDEX IF NOT EXISTS events_run ON events(run_id,seq);
        ''')
        if recover:
            self.db.execute("UPDATE runs SET status='interrupted',error='Приложение было перезапущено. История сохранена; повторите запрос.' WHERE status IN ('queued','running')")
        self.db.commit()

    def execute(self, query, args=()):
        with self.lock:
            cur = self.db.execute(query, args)
            self.db.commit()
            return cur.lastrowid

    def rows(self, query, args=()):
        with self.lock:
            return [dict(row) for row in self.db.execute(query, args).fetchall()]

    def one(self, query, args=()):
        rows = self.rows(query, args)
        return rows[0] if rows else None

    def create_chat(self, title='Новый чат', profile='assistant'):
        identifier = uuid.uuid4().hex
        now = time.time()
        self.execute('INSERT INTO chats(id,title,created,updated,profile) VALUES(?,?,?,?,?)', (identifier, title, now, now, profile))
        return self.chat(identifier)

    def chat(self, identifier):
        return self.one('SELECT * FROM chats WHERE id=?', (identifier,))

    def messages(self, chat_id, after=0):
        rows = self.rows('SELECT * FROM messages WHERE chat_id=? AND id>? ORDER BY id', (chat_id, after))
        for row in rows:
            row['extra'] = json.loads(row['extra'])
        return rows

    def message(self, chat_id, role, content='', extra=None):
        identifier = self.execute('INSERT INTO messages(chat_id,role,content,extra,created) VALUES(?,?,?,?,?)',
                                  (chat_id, role, content, json.dumps(extra or {}, ensure_ascii=False), time.time()))
        self.execute('UPDATE chats SET updated=? WHERE id=?', (time.time(), chat_id))
        return identifier

    def update_message(self, identifier, content, extra=None):
        if extra is None:
            self.execute('UPDATE messages SET content=? WHERE id=?', (content, identifier))
        else:
            self.execute('UPDATE messages SET content=?,extra=? WHERE id=?', (content, json.dumps(extra, ensure_ascii=False), identifier))

    def event(self, run_id, kind, data):
        return self.execute('INSERT INTO events(run_id,type,data,created) VALUES(?,?,?,?)',
                            (run_id, kind, json.dumps(data, ensure_ascii=False), time.time()))

    def setting(self, key, default=None):
        row = self.one('SELECT value FROM settings WHERE key=?', (key,))
        return json.loads(row['value']) if row else default

    def save_setting(self, key, value):
        self.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (key, json.dumps(value, ensure_ascii=False)))

    def consume_steering(self, chat_id, parent_id):
        result = []
        with self.lock, self.db:
            rows = self.db.execute("SELECT id FROM runs WHERE chat_id=? AND status='steering' ORDER BY created", (chat_id,)).fetchall()
            for row in rows:
                event = self.db.execute("SELECT data FROM events WHERE run_id=? AND type='request' ORDER BY seq LIMIT 1", (row['id'],)).fetchone()
                if not event:
                    continue
                request = json.loads(event['data'])
                extra = {'files': request.get('files', []), 'run_id': parent_id, 'steered_from': row['id']}
                cur = self.db.execute('INSERT INTO messages(chat_id,role,content,extra,created) VALUES(?,?,?,?,?)', (chat_id, 'user', request['message'], json.dumps(extra, ensure_ascii=False), time.time()))
                self.db.execute("UPDATE runs SET status='steered',updated=? WHERE id=?", (time.time(), row['id']))
                result.append({'id': cur.lastrowid, 'role': 'user', 'content': request['message'], 'extra': extra})
        return result

    def search(self, chat_id, query):
        terms = [t.casefold() for t in query.split() if len(t) > 1][:12]
        candidates = self.rows('SELECT id,role,content FROM messages WHERE chat_id=? ORDER BY id DESC', (chat_id,))
        candidates += [{'id': f['id'], 'role': 'file', 'content': f['text'], 'name': f['name']}
                       for f in self.rows('SELECT * FROM files WHERE chat_id=?', (chat_id,))]
        ranked = []
        for item in candidates:
            body = item['content'] or ''
            score = sum(body.casefold().count(term) for term in terms)
            if score:
                pos = min((body.casefold().find(t) for t in terms if t in body.casefold()), default=0)
                ranked.append((score, {**item, 'content': body[max(0, pos - 300):pos + 3500]}))
        return [r[1] for r in sorted(ranked, key=lambda x: x[0], reverse=True)[:8]]
