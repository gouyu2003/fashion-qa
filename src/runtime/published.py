"""Version-bound server credentials and isolated published conversations."""
import hashlib
import json
import os
import secrets
import time
from uuid import uuid4

from src.runtime.chat_context import ContextResolutionError, context_config
from src.runtime.chat_store import chat_run_context, chat_turn
from src.runtime.interactive import ExecutionFailure, SubmissionBusy, request_fingerprint
from src.runtime.system_store import SystemFailure


class PublishedError(Exception):
    def __init__(self, status, code, message, retry=None):
        super().__init__(message)
        self.status, self.code, self.retry = status, code, retry


def key_view(row):
    item = dict(row)
    item.pop('digest', None)
    item['allow_web_search'] = bool(item['allow_web_search'])
    if item['status'] != 'revoked' and item['expires_at'] and item['expires_at'] <= time.time():
        item['status'] = 'expired'
    return item


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def invalid_key():
    return PublishedError(401, 'invalid_key', '密钥无效或已失效。')


class PublishedService:
    def __init__(self, interactive, systems):
        self.interactive, self.systems = interactive, systems
        self.repository = interactive.repository
        self.limit = max(1, int(os.getenv('MAQA_API_REQUESTS_PER_MINUTE', '20')))
        with self.repository._connection() as db:
            # Messages point to canonical run data. No second, potentially stale copy of answers.
            db.executescript("""
                CREATE TABLE IF NOT EXISTS api_keys (
                    key_id TEXT PRIMARY KEY, system_id TEXT NOT NULL, system_version TEXT NOT NULL,
                    name TEXT NOT NULL, digest TEXT NOT NULL UNIQUE, masked_key TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('enabled','disabled','revoked')),
                    created_by TEXT NOT NULL REFERENCES users(id), created_at REAL NOT NULL, expires_at REAL,
                    allow_web_search INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS api_release ON api_keys(system_id, system_version);
                CREATE TABLE IF NOT EXISTS api_conversations (
                    conversation_id TEXT PRIMARY KEY, key_id TEXT NOT NULL REFERENCES api_keys(key_id),
                    user_id TEXT NOT NULL, config_json TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS api_call_logs (
                    run_id TEXT PRIMARY KEY REFERENCES runs(run_id),
                    key_id TEXT NOT NULL REFERENCES api_keys(key_id), user_id TEXT NOT NULL,
                    request_id TEXT NOT NULL, conversation_id TEXT NOT NULL REFERENCES api_conversations(conversation_id),
                    created_at REAL NOT NULL, UNIQUE(key_id,user_id,request_id));
                CREATE INDEX IF NOT EXISTS api_recent ON api_call_logs(key_id,created_at DESC);
                CREATE TABLE IF NOT EXISTS api_messages (
                    message_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES api_conversations(conversation_id),
                    turn_index INTEGER NOT NULL, run_id TEXT NOT NULL REFERENCES api_call_logs(run_id),
                    role TEXT NOT NULL CHECK(role IN ('user','assistant')), UNIQUE(conversation_id,turn_index,role));
            """)

            db.execute('BEGIN IMMEDIATE')
            if 'allow_web_search' not in {row['name'] for row in db.execute('PRAGMA table_info(api_keys)')}:
                db.execute('ALTER TABLE api_keys ADD COLUMN allow_web_search INTEGER NOT NULL DEFAULT 0')

    def create(self, system_id, version, name, expires, creator, allow_web_search=False):
        self.systems.run_snapshot(system_id, version)
        token = 'fqa-' + secrets.token_urlsafe(32)
        key_id = uuid4().hex
        with self.repository._connection() as db:
            db.execute("""INSERT INTO api_keys(key_id,system_id,system_version,name,digest,masked_key,
                status,created_by,created_at,expires_at,allow_web_search) VALUES(?,?,?,?,?,?,'enabled',?,?,?,?)""",
                (key_id, system_id, version, name, digest(token), 'fqa-…' + token[-6:], creator, time.time(), expires,
                 allow_web_search))
            return {**self.get_key(db, key_id), 'api_key': token}

    @staticmethod
    def get_key(db, key_id):
        row = db.execute('SELECT * FROM api_keys WHERE key_id=?', (key_id,)).fetchone()
        if not row:
            raise PublishedError(404, 'key_not_found', '密钥不存在。')
        return key_view(row)

    def keys(self, system_id, version):
        self.systems.version(system_id, version)
        with self.repository._connection() as db:
            return [key_view(row) for row in db.execute("""SELECT k.*,COUNT(l.run_id) AS calls,
                MAX(l.created_at) AS last_used_at FROM api_keys k LEFT JOIN api_call_logs l USING(key_id)
                WHERE system_id=? AND system_version=? GROUP BY k.key_id ORDER BY k.created_at DESC""",
                (system_id, version))]

    def change(self, key_id, name=None, status=None, allow_web_search=None):
        with self.repository._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            item = self.get_key(db, key_id)
            if item['status'] == 'revoked' or (item['status'] == 'expired' and status != 'revoked'):
                raise PublishedError(409, 'key_inactive', '已失效的密钥无法恢复。')
            db.execute('''UPDATE api_keys SET name=COALESCE(?,name),status=COALESCE(?,status),
                          allow_web_search=COALESCE(?,allow_web_search) WHERE key_id=?''',
                       (name, status, allow_web_search, key_id))
            return self.get_key(db, key_id)

    def revoke_system(self, system_id):
        with self.repository._connection() as db:
            db.execute("UPDATE api_keys SET status='revoked' WHERE system_id=?", (system_id,))

    def check(self, key, *, web_search=False):
        with self.repository._connection() as db:
            current = self.get_key(db, key['key_id'])
            if current['status'] != 'enabled':
                raise invalid_key()
            if web_search and not current['allow_web_search']:
                raise PublishedError(403, 'web_search_forbidden', '当前 API Key 未开启联网搜索权限，请联系管理员。')
        # The systems store is a separate database. Always fail closed even if a
        # process stopped between deleting a release and revoking its keys.
        with self.systems.connection() as db:
            if not db.execute('SELECT 1 FROM releases WHERE system_id=? AND version=?',
                              (key['system_id'], int(key['system_version'][1:]))).fetchone():
                raise invalid_key()

    def authenticate(self, token, system_id):
        if not token.startswith('fqa-') or len(token) != 47:
            raise invalid_key()
        with self.repository._connection() as db:
            row = db.execute('SELECT * FROM api_keys WHERE digest=?', (digest(token),)).fetchone()
            if not row:
                raise invalid_key()
            key = key_view(row)
        self.check(key)
        if key['system_id'] != system_id:
            raise PublishedError(403, 'system_forbidden', '密钥未授权此系统。')
        return key

    def calls(self, key_id, status=None, start=None, end=None, page=1, size=20):
        self.interactive.reconcile_all()
        sql = ' FROM api_call_logs l JOIN runs r USING(run_id) WHERE l.key_id=?'
        args = [key_id]
        for clause, value in [('r.status=?', status), ('l.created_at>=?', start), ('l.created_at<?', end)]:
            if value is not None:
                sql += ' AND ' + clause
                args.append(value)
        with self.repository._connection() as db:
            self.get_key(db, key_id)
            stats = dict(db.execute("""SELECT COUNT(*) AS total, SUM(r.status='completed') AS succeeded,
                SUM(r.status!='running') AS finished, ROUND(AVG(duration_ms)) AS avg_duration_ms,
                SUM(total_tokens) AS total_tokens""" + sql, args).fetchone())
            stats['success_rate'] = stats['succeeded']/stats['finished'] if stats['finished'] else None
            items = db.execute("""SELECT run_id,user_id,request_id,conversation_id,l.created_at,
                r.status,r.error_type,r.duration_ms,r.total_tokens,
                json_extract(r.config_snapshot_json,'$._chat.web_search_enabled') AS web_search,
                json_extract(r.final_state_json,'$.chat_context.web_search_status') AS web_search_status""" + sql +
                ' ORDER BY l.created_at DESC LIMIT ? OFFSET ?', (*args, size, (page-1)*size))
            calls = []
            for row in items:
                item = dict(row)
                item['web_search'] = bool(item['web_search'])
                if not item['web_search']:
                    item['web_search_status'] = 'disabled'
                calls.append(item)
            return {'stats': stats, 'items': calls}

    @staticmethod
    def conversation(db, key_id, user_id, cid):
        row = db.execute('SELECT config_json FROM api_conversations WHERE conversation_id=? AND key_id=? AND user_id=?',
                         (cid, key_id, user_id)).fetchone()
        if not row or not user_id:
            raise PublishedError(404, 'conversation_not_found', '会话不存在。')
        return json.loads(row['config_json'])

    @staticmethod
    def history(db, cid):
        rows = db.execute("""SELECT m.message_id,m.turn_index,m.role,r.question,r.final_state_json
            FROM api_messages m JOIN runs r USING(run_id)
            WHERE m.conversation_id=? AND r.status='completed'
            ORDER BY m.turn_index DESC,m.role ASC LIMIT 6""", (cid,)).fetchall()
        history = []
        for row in reversed(rows):
            state = json.loads(row['final_state_json'] or '{}') if row['role'] == 'assistant' else {}
            history.append({'message_id': row['message_id'], 'turn_index': row['turn_index'], 'role': row['role'],
                'status': 'completed', 'context': state.get('chat_context', {}),
                'content': row['question'] if row['role'] == 'user' else state.get('answer', '')})
        return history

    def submit(self, key, question, user_id, conversation_id, request_id, web_search=False):
        # Check before replay and again in the transaction reserving a new run.
        # Once accepted the turn owns its web permission, independent of later edits.
        self.check(key, web_search=web_search)
        kid = key['key_id']
        unique = 'published:' + request_fingerprint([kid, user_id, request_id])
        # Preserve the original fingerprint for all offline requests, including old retries.
        fingerprint = request_fingerprint([question, conversation_id, True] if web_search else [question, conversation_id])
        cid = conversation_id or uuid4().hex
        with self.repository._connection() as db:
            if conversation_id:
                self.conversation(db, kid, user_id, cid)
        try:
            existing = self.interactive.existing(unique, fingerprint)
            if existing:
                return self.receipt(existing['run_id'])
            snapshot = self.systems.run_snapshot(key['system_id'], key['system_version'])
            context = chat_run_context(snapshot, question)
            config = context_config(context.config_snapshot)

            def prepare(current):
                # Runs, messages, rate check and idempotency reservation share the
                # InteractiveRuns submission transaction (same thread and connection).
                with self.repository._connection() as db:
                    self.check(key, web_search=web_search)
                    recent = db.execute('SELECT COUNT(*) AS n,MIN(created_at) AS oldest FROM api_call_logs '
                                        'WHERE key_id=? AND created_at>?', (kid, time.time()-60)).fetchone()
                    if recent['n'] >= self.limit:
                        raise PublishedError(429, 'rate_limited', '密钥请求过于频繁。',
                                             max(1, int(recent['oldest'] + 61 - time.time())))
                    if conversation_id:
                        frozen = self.conversation(db, kid, user_id, cid)
                    else:
                        db.execute('INSERT INTO api_conversations VALUES(?,?,?,?)',
                                   (cid, kid, user_id, json.dumps(config, ensure_ascii=False)))
                        frozen = config
                    turn = chat_turn(cid, self.history(db, cid), frozen, web_search=web_search)
                    turn['published_api'] = True
                    turn['turn_index'] = db.execute('SELECT COALESCE(MAX(turn_index),0)+1 FROM api_messages '
                                                    'WHERE conversation_id=?', (cid,)).fetchone()[0]
                    current.config_snapshot['_chat'] = turn
                    return current

            def reserved(current):
                with self.repository._connection() as db:
                    db.execute('INSERT INTO api_call_logs VALUES(?,?,?,?,?,?)',
                               (current.run_id, kid, user_id, request_id, cid, time.time()))
                    for role in ('user', 'assistant'):
                        db.execute('INSERT INTO api_messages VALUES(?,?,?,?,?)',
                                   (uuid4().hex, cid, current.config_snapshot['_chat']['turn_index'], current.run_id, role))

            submitted = self.interactive.submit(context, unique, fingerprint, prepare=prepare, on_reserved=reserved)
            return self.receipt(submitted['run_id'])
        except (SystemFailure, ContextResolutionError) as exc:
            raise PublishedError(409, 'release_unavailable', '当前发布版本不可用，请联系管理员。') from exc
        except ExecutionFailure as exc:
            if isinstance(exc, SubmissionBusy):
                raise PublishedError(503, 'service_busy', '当前问答服务繁忙，请稍后重试。', 5) from exc
            if exc.status == 503:
                raise PublishedError(503, 'worker_failed', '问答任务启动失败。') from exc
            raise PublishedError(409, 'request_conflict', '请求编号已用于其他内容。') from exc

    def receipt(self, run_id):
        with self.repository._connection() as db:
            return dict(db.execute('SELECT run_id,conversation_id,request_id FROM api_call_logs WHERE run_id=?',
                                   (run_id,)).fetchone())
