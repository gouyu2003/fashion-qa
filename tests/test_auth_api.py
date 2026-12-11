from contextlib import closing
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from backend.app import app
from backend.auth_api import COOKIE
from backend.auth_store import AuthSettings, AuthStore, password_hash
from scripts.http_session import login_client
from src.runtime.chat_store import ChatStore
from src.runtime.sqlite_repository import SQLiteRunRepository


def browser(host='127.0.0.1'):
    return TestClient(app, base_url=f'http://{host}:8100', client=('127.0.0.1', 50000))


@pytest.fixture
def clients(tmp_path, monkeypatch):
    for key, name in [('RUN_DB_PATH', 'runs.sqlite3'), ('SYSTEMS_DIR', 'systems'), ('KNOWLEDGE_DIR', 'knowledge')]:
        monkeypatch.setenv(f'MAQA_{key}', str(tmp_path / name))
    with browser() as anon, closing(browser()) as admin, closing(browser('localhost')) as member:
        app.state.interactive.launcher = lambda *_: None
        yield anon, admin, member


def test_auth_policy_ownership_public_fields_and_stream(clients):
    anon, admin, member = clients
    assert anon.get('/api/v1/health').status_code == 200
    assert anon.get('/api/v1/systems').status_code == 401
    assert anon.get('/docs').status_code == 401
    login_client(admin, 'admin', 'admin123')
    login_client(member, 'user', 'user123', origin='http://localhost:5273')
    assert member.get('/api/v1/auth/me').json()['user']['role'] == 'user'
    for path in ('/docs', '/api/v1/runs', '/api/v1/system/options', '/api/v1/users',
                 '/api/v1/knowledge/embedding-index', '/api/v1/evaluations/jobs', '/api/v1/protocols'):
        assert member.get(path).status_code == 403, path
    assert member.post('/api/v1/qa/runs', json={'question': '测试'}).status_code == 403
    assert member.get('/api/v1/knowledge/sources').status_code == 200

    systems = app.state.system_store
    system = systems.create({'name': '测试发布系统', 'description': '', 'workflow_id': 'multi_hop_qa_v0',
                             'source_id': 'hotpotqa_fixture', 'source_version': None})
    key = system['system_id']
    assert member.get('/api/v1/systems').json() == {'items': []}
    systems.publish(key, 1)
    published = member.get('/api/v1/systems').json()['items'][0]
    assert set(published) == {'system_id', 'name', 'versions'}
    assert published['versions'][0]['version'] == 'v1'
    assert member.get(f'/api/v1/systems/{key}/versions/v1').status_code == 403
    draft = {'system_id': key, 'draft_revision': 1, 'client_request_id': 'same'}
    assert member.post('/api/v1/conversations', json=draft).status_code == 403
    admin_chat = admin.post('/api/v1/conversations', json=draft).json()['conversation_id']
    payload = {'system_id': key, 'system_version': 'v1', 'client_request_id': 'same'}
    doc = member.post('/api/v1/conversations', json=payload).json()
    assert 'config_snapshot' not in doc and 'draft_revision' not in doc['system_ref']
    cid = doc['conversation_id']
    assert cid != admin_chat
    assert member.post('/api/v1/conversations', json=payload).json()['conversation_id'] == cid
    assert member.get('/api/v1/conversations').json()['items'][0]['conversation_id'] == cid
    assert admin.get(f'/api/v1/conversations/{cid}').status_code == 404
    assert member.delete(f'/api/v1/conversations/{admin_chat}').status_code == 404

    message = {'question': '测试问题', 'client_request_id': 'turn'}
    private = admin.post(f'/api/v1/conversations/{admin_chat}/messages', json=message).json()['run_id']
    busy = member.post(f'/api/v1/conversations/{cid}/messages', json=message)
    assert busy.status_code == 409 and private not in busy.text
    for suffix in ('', '/status', '/events/stream'):
        assert member.get(f'/api/v1/runs/{private}{suffix}').status_code == 404
    assert member.post(f'/api/v1/runs/{private}/cancel').status_code == 404
    app.state.interactive.settle(private, 'cancelled', 'cancelled', 'internal detail')
    submit = member.post(f'/api/v1/conversations/{cid}/messages', json=message)
    assert submit.status_code == 202 and 'diagnostic_calls' not in submit.json()
    run_id = submit.json()['run_id']
    url = f'/api/v1/runs/{run_id}'
    token = member.cookies[COOKIE]
    frames = app.state.interactive.subscribe(run_id, public=True, can_stream=lambda: app.state.auth.session(token) is not None)
    assert 'run_activity' in next(frames)
    assert member.post('/api/v1/auth/logout').status_code == 204
    with pytest.raises(StopIteration):
        next(frames)
    assert app.state.interactive.status(run_id)['status'] == 'queued'
    login_client(member, 'user', 'user123')
    assert member.get(url + '/events').status_code == 403
    from src.runtime.chat_stream import ChatAnswerStream
    answer_stream = ChatAnswerStream(app.state.run_service.repository, run_id)
    answer_stream.reset('general')
    answer_stream.delta('general', '成员可见的回答')
    answer_stream.flush('general')
    assert member.post(url + '/cancel').status_code == 200
    app.state.interactive.settle(run_id, 'cancelled', 'cancelled', 'internal detail')
    assert member.get(url).json()['system_ref']['system_version'] == 'v1'
    stream = member.get(url + '/events/stream')
    assert 'run_cancelled' in stream.text and 'internal detail' not in stream.text
    assert 'config_snapshot' not in stream.text and 'diagnostic_calls' not in stream.text
    answer_stream_response = member.get(url + '/events/stream?after_answer_sequence=-1')
    assert '成员可见的回答' in answer_stream_response.text
    assert 'node_started' not in answer_stream_response.text and 'config_snapshot' not in answer_stream_response.text
    resumed = member.get(url + '/events/stream?after_answer_sequence=1')
    assert 'answer_delta' not in resumed.text
    # A settled run cannot accept additional model output.
    answer_stream.delta('general', '迟到的内容')
    answer_stream.flush('general')
    assert '迟到的内容' not in member.get(url + '/events/stream?after_answer_sequence=-1').text
    messages_url = f'/api/v1/conversations/{cid}/messages'
    messages = member.get(messages_url).json()['items']
    assert 'internal detail' not in str(messages)
    retry = member.post(messages_url, json={'question': '好的', 'client_request_id': 'ack'}).json()['run_id']
    app.state.interactive.settle(retry, 'failed', 'chat_context_error', '暂时无法处理这条消息，请重试。')
    assert member.get(messages_url).json()['items'][-1]['error'] == '暂时无法处理这条消息，请重试。'
    assert member.delete(f'/api/v1/conversations/{cid}').status_code == 204
    assert member.get(url).status_code == 404
    assert admin.get(url).status_code == 200


def test_csrf_password_revocation_and_throttle(clients, monkeypatch):
    anon, admin, member = clients
    login = {'username': 'admin', 'password': 'admin123'}
    assert anon.post('/api/v1/auth/login', json=login, headers={'Origin': 'https://other.example'}).status_code == 403
    assert anon.post('/api/v1/auth/login', json=login).status_code == 403
    owner = login_client(admin, **login)
    member_account = login_client(member, 'user', 'user123')
    new_account = admin.post('/api/v1/users', json={'username': 'planner', 'password': 'planner8'})
    assert new_account.status_code == 201
    assert set(new_account.json()) == {'id', 'username', 'role', 'enabled'}
    assert member.post('/api/v1/users', json={'username': 'forbidden', 'password': 'planner8'}).status_code == 403
    cookie = member.cookies[COOKIE]
    assert member.post('/api/v1/auth/logout', headers={'X-CSRF-Token': ''}).status_code == 403
    assert member.post('/api/v1/auth/logout', headers={'Origin': 'https://other.example'}).status_code == 403
    assert admin.patch(f"/api/v1/users/{owner['id']}", json={'enabled': False}).status_code == 409
    assert admin.patch(f"/api/v1/users/{member_account['id']}", json={'enabled': False}).status_code == 200
    assert app.state.auth.session(cookie) is None
    assert member.get('/api/v1/auth/me').status_code == 401
    assert admin.patch(f"/api/v1/users/{member_account['id']}", json={'enabled': True}).status_code == 200
    assert admin.put(f"/api/v1/users/{member_account['id']}/password", json={'new_password': 'changed8'}).status_code == 204
    login_client(member, 'user', 'changed8')
    old = member.cookies[COOKIE]
    result = member.put('/api/v1/auth/password', json={'current_password': 'changed8', 'new_password': 'renewed8'})
    assert result.status_code == 204 and app.state.auth.session(old) is None
    assert member.get('/api/v1/auth/me').status_code == 401
    login_client(member, 'user', 'renewed8')
    assert member.post('/api/v1/auth/logout').status_code == 204
    assert member.get('/api/v1/auth/me').status_code == 401

    now = [1000]
    monkeypatch.setattr('backend.auth_store.time', lambda: now[0])
    for i in range(5):
        result = anon.post('/api/v1/auth/login', headers={'Origin': 'http://127.0.0.1:5273'},
                           json={'username': ' ADMIN ', 'password': 'wrong'})
        assert result.status_code == (429 if i == 4 else 401)
    assert result.headers['Retry-After'] == '60'
    now[0] += 60
    login_client(anon, **login)
    now[0] += 8 * 60 * 60
    assert anon.get('/api/v1/auth/me').status_code == 401


def test_legacy_chat_migration_is_idempotent(tmp_path):
    repo = SQLiteRunRepository(tmp_path / 'old.sqlite3')
    repo.initialize()
    with repo._connection() as db:
        db.execute('''CREATE TABLE conversations (conversation_id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
            request_hash TEXT NOT NULL, title TEXT NOT NULL, snapshot_json TEXT NOT NULL,
            context_config_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
        db.execute('INSERT INTO conversations VALUES (?,?,?,?,?,?,?,?)', (
            'existing', 'client-key', 'hash', '旧会话', json.dumps({'system_ref': {}}), '{}', 'start', 'start'))
    auth = AuthStore(repo, AuthSettings(False, frozenset()))
    owner = auth.initialize()
    chat = ChatStore(repo, None, None, owner)
    chat.initialize()
    chat.initialize()
    with repo._connection() as db:
        assert tuple(db.execute('SELECT conversation_id,request_key,owner_user_id FROM conversations').fetchone()) == (
            'existing', 'client-key', owner)
        assert not db.execute('PRAGMA foreign_key_check').fetchall()
    with closing(sqlite3.connect(tmp_path / 'old.sqlite3.pre-auth-backup')) as backup:
        assert backup.execute('SELECT title FROM conversations').fetchone() == ('旧会话',)


def test_local_member_upgrade_preserves_chat_owner_and_revokes_sessions(clients):
    _, _, client = clients
    store = app.state.auth
    salt = b'legacy-test-salt'
    with store.repository._connection() as db:
        db.execute("UPDATE users SET username='demo', salt=?, password_hash=? WHERE username='user'",
                   (salt, password_hash('demo123', salt)))
    member = login_client(client, 'demo', 'demo123')
    old_cookie = client.cookies[COOKIE]
    systems = app.state.system_store
    system = systems.create({'name': '测试发布系统', 'description': '', 'workflow_id': 'multi_hop_qa_v0',
                             'source_id': 'hotpotqa_fixture', 'source_version': None})
    systems.publish(system['system_id'], 1)
    payload = {'system_id': system['system_id'], 'system_version': 'v1', 'client_request_id': 'legacy-chat'}
    conversation = client.post('/api/v1/conversations', json=payload).json()['conversation_id']

    store.initialize()
    store.initialize()
    assert store.session(old_cookie) is None
    assert client.post('/api/v1/auth/login', json={'username': 'demo', 'password': 'demo123'}).status_code == 401
    assert login_client(client, 'user', 'user123')['id'] == member['id']
    assert client.get(f'/api/v1/conversations/{conversation}').status_code == 200
    assert {account['username'] for account in store.users()} == {'admin', 'user'}
    admin = next(account for account in store.users() if account['role'] == 'admin')
    store.set_password(admin['id'], 'custom-admin8')
    with pytest.raises(RuntimeError, match='更换 user 的本机演示密码'):
        AuthStore(store.repository, AuthSettings(enterprise=True, origins=frozenset())).initialize()


def test_enterprise_access_requires_custom_passwords_and_secure_cookie(tmp_path, monkeypatch):
    for key, name in [('RUN_DB_PATH', 'runs.sqlite3'), ('SYSTEMS_DIR', 'systems'), ('KNOWLEDGE_DIR', 'knowledge')]:
        monkeypatch.setenv(f'MAQA_{key}', str(tmp_path / name))
    monkeypatch.setenv('MAQA_AUTH_MODE', 'enterprise')
    monkeypatch.setenv('MAQA_AUTH_ORIGIN', 'https://fashion.example')
    monkeypatch.setenv('MAQA_BOOTSTRAP_ADMIN_PASSWORD', 'admin-custom8')
    monkeypatch.setenv('MAQA_BOOTSTRAP_DEMO_PASSWORD', 'member-custom8')
    with TestClient(app, base_url='https://fashion.example') as client:
        response = client.post('/api/v1/auth/login', headers={'Origin': 'https://fashion.example'},
                               json={'username': 'admin', 'password': 'admin-custom8'})
        assert response.status_code == 200
        cookie = response.headers['Set-Cookie'].lower()
        assert 'httponly' in cookie and 'secure' in cookie and 'samesite=lax' in cookie
        assert client.get('/api/v1/auth/me').json()['user']['role'] == 'admin'
        assert client.post('/api/v1/auth/login', headers={'Origin': 'https://fashion.example'},
                           json={'username': 'demo', 'password': 'demo123'}).status_code == 401
