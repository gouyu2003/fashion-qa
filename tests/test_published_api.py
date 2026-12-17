"""Offline, HTTP-level contracts for published systems."""
import asyncio
import json
from contextlib import closing
from types import SimpleNamespace
import time

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.published_api import responses
from scripts.http_session import login_client
from src.runtime.chat_stream import ChatAnswerStream
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository


def browser():
    return TestClient(app, base_url='http://127.0.0.1:8100', client=('127.0.0.1', 50000))


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '1')
    monkeypatch.setenv('MAQA_SYSTEMS_DIR', str(tmp_path / 'systems'))
    monkeypatch.setenv('MAQA_KNOWLEDGE_DIR', str(tmp_path / 'knowledge'))
    repo = SQLiteRunRepository(tmp_path / 'runs.sqlite3')
    history = []

    def resolve(chat, question, collector):
        history.append(chat['history'])
        return dict(intent='standalone', resolved_question=question,
                    knowledge_question='' if question.startswith('仅联网') else question,
                    needs_web_search='联网' in question, web_query='夏季服饰趋势',
                    general_question='', used_message_ids=[], clarification='')

    class Graph:
        def stream(self, state, **kwargs):
            yield {'type': 'updates', 'data': {'answer_validator_v0': {'answer': '克重 220', 'verified': True,
                'supporting_evidence': [{'text': '克重：220', 'filename': '面料.xlsx', 'sheet_name': '样品',
                    'row_number': 12, 'chunk_id': 'private', 'evidence_id': 'E1', 'source_title': '面料'}]}}}

    monkeypatch.setattr('src.runtime.chat_context.resolve_context', resolve)
    service = RunService(repo, graph_factory=lambda _: Graph())
    monkeypatch.setattr(app.state, 'run_service_factory', lambda: service)
    with browser() as admin, closing(browser()) as client:
        login_client(admin, 'admin', 'admin123')
        systems = app.state.system_store
        draft = dict(name='面料', description='', workflow_id='multi_hop_qa_v0',
                     source_id='hotpotqa_fixture', source_version=None)
        sid = systems.create(draft)['system_id']
        url = f'/api/v1/published/{sid}/chat'
        keys = f'/api/v1/systems/{sid}/versions/v1/api-keys'
        assert admin.post(keys, json={'name': '官网'}).status_code == 404
        systems.publish(sid, 1)
        result = admin.post(keys, json={'name': '官网'})
        assert result.status_code == 201, result.text
        key = result.json()
        headers = {'Authorization': 'Bearer ' + key['api_key']}
        payload = {'user_id': 'alice', 'request_id': 'first', 'question': '克重是多少？'}
        def ask(**fields):
            return client.post(url, headers=headers, json={**payload, **fields})
        yield SimpleNamespace(admin=admin, client=client, keys=keys, key=key, repo=repo, sid=sid, draft=draft,
            path='/api/v1/api-keys/' + key['key_id'], url=url, headers=headers, ask=ask, payload=payload,
            service=app.state.published, history=history, systems=systems)


def test_credentials(api):
    a = api
    contract = a.admin.get('/openapi.json').json()['paths']['/api/v1/published/{system_id}/chat']['post']
    assert {'PublishedKey': []} in contract['security']
    assert a.admin.post(a.url, json=a.payload).status_code == 401
    assert a.client.get(a.keys, headers=a.headers).status_code == 401
    assert a.client.post(a.url.replace(a.sid, 'other'), headers=a.headers, json=a.payload).status_code == 403
    assert a.ask(draft_revision=1).status_code == 422
    assert a.ask(question=' ').status_code == 422
    assert a.admin.post(a.keys, json={'name': '旧', 'expires_at': '2001-01-01T00:00:00Z'}).status_code == 422
    with closing(browser()) as member:
        login_client(member, 'user', 'user123')
        assert member.get(a.keys).status_code == 403
        assert member.post(a.keys, json={'name': 'test'}).status_code == 403
        assert member.delete(a.path).status_code == 403
    info = a.admin.get(a.keys)
    assert 'digest' not in info.text and a.key['api_key'] not in info.text
    with a.repo._connection() as db:
        assert a.key['api_key'] not in str(tuple(db.execute('SELECT * FROM api_keys').fetchone()))
    assert a.admin.patch(a.path, json={'status': 'disabled'}).status_code == 200
    assert a.ask().status_code == 401
    assert a.admin.patch(a.path, json={'name': 'new', 'status': 'enabled'}).json()['name'] == 'new'
    assert a.admin.delete(a.path).json()['status'] == 'revoked'
    assert a.admin.patch(a.path, json={'status': 'enabled'}).status_code == 409
    assert a.admin.patch(a.path, json={'allow_web_search': True}).status_code == 409
    assert a.ask().status_code == 401


def test_json_history_retry_scope_and_stats(api):
    a = api
    a.systems.save(a.sid, 1, {**a.draft, 'name': '第二版'})
    a.systems.publish(a.sid, 2)
    result = a.ask()
    assert result.status_code == 200, result.text
    assert result.headers['content-type'] == 'application/json; charset=utf-8'
    answer = result.json()
    assert answer['system_version'] == 'v1' and '220' in answer['answer']
    assert answer['sources'] == [dict(text='克重：220', filename='面料.xlsx', sheet_name='样品',
                                      row_number=12, evidence_id='E1', source_title='面料')]
    assert a.ask().json() == answer and len(a.history) == 1
    assert a.ask(question='其他问题').status_code == 409
    cid = answer['conversation_id']
    follow = dict(request_id='second', conversation_id=cid, question='它的颜色呢？')
    assert a.ask(**follow, user_id='bob').status_code == 404
    assert a.ask(**follow, user_id=None).status_code == 422
    token = a.admin.post(a.keys, json={'name': 'other'}).json()['api_key']
    assert a.client.post(a.url, headers={'Authorization': 'Bearer ' + token},
                         json={**a.payload, **follow}).status_code == 404
    second = a.ask(**follow, stream=True)
    assert 'event: started' in second.text and 'event: completed' in second.text
    assert 'config_snapshot' not in second.text and 'node_started' not in second.text
    assert '克重：220' in second.text
    assert [m['role'] for m in a.history[-1]] == ['user', 'assistant']
    assert a.admin.get('/api/v1/conversations').json()['items'] == []
    calls = a.admin.get(a.path + '/calls?size=1&status=completed').json()
    assert len(calls['items']) == 1 and calls['stats']['total'] == 2
    assert a.admin.get(a.path + '/stats').json()['success_rate'] == 1
    assert a.admin.get(a.path + '/calls?end=1').json()['items'] == []
    from src.runtime.published import PublishedService
    app.state.published = PublishedService(app.state.interactive, a.systems)
    assert a.ask().json() == answer


def test_busy_rate_limit_expiry_and_deletion(api):
    a = api
    a.service.interactive.launcher = lambda *args: None
    item = a.service.submit(a.key, '测试', 'alice', None, 'busy')
    busy = a.ask()
    assert busy.headers['content-type'] == 'application/json; charset=utf-8'
    assert busy.status_code == 503 and busy.headers['Retry-After'] == '5'
    assert busy.json()['error']['code'] == 'service_busy' and item['run_id'] not in busy.text
    assert a.service.submit(a.key, '测试', 'alice', None, 'busy') == item
    a.service.interactive.settle(item['run_id'], 'cancelled', 'cancelled', 'internal')
    a.service.limit = 1
    limited = a.ask()
    assert limited.status_code == 429 and int(limited.headers['Retry-After']) > 0
    with a.repo._connection() as db:
        assert db.execute('SELECT COUNT(*) FROM api_conversations').fetchone()[0] == 1
        db.execute('UPDATE api_keys SET expires_at=?', (time.time()-1,))
    assert a.admin.patch(a.path, json={'allow_web_search': True}).status_code == 409
    assert a.ask().status_code == 401
    fresh = a.admin.post(a.keys, json={'name': 'fresh'}).json()
    assert a.admin.delete(f'/api/v1/systems/{a.sid}?expected_revision=1').status_code == 200
    assert a.client.post(a.url, headers={'Authorization': 'Bearer ' + fresh['api_key']},
                         json=a.payload).status_code == 401


def test_sse_events_and_terminal_error(api):
    a = api
    def launch(manager, context):
        stream = ChatAnswerStream(a.repo, context.run_id)
        stream.reset('knowledge')
        stream.delta('knowledge', '测试')
        stream.replace('knowledge', '替换')
        manager.settle(context.run_id, 'failed', 'timeout', 'private')
    a.service.interactive.launcher = launch
    result = a.ask(stream=True)
    assert 'event: error' in result.text and 'private' not in result.text
    assert a.ask().status_code == 504
    assert len(a.admin.get(a.path + '/calls').json()['items']) == 1


def test_progressive_stream_stops_on_revocation(api):
    a = api
    a.service.interactive.launcher = lambda *args: None
    receipt = a.service.submit(a.key, '问题', 'employee', None, 'stream-1')
    run_id = receipt['run_id']
    writer = ChatAnswerStream(a.repo, run_id)

    async def consume():
        stream = responses(a.service, a.key, receipt, True)
        assert 'event: started' in await anext(stream)
        writer.reset('knowledge')
        writer.delta('knowledge', '第一段')
        assert 'answer_reset' in await anext(stream)
        assert '第一段' in await anext(stream)
        assert a.repo.get_run(run_id).status == 'running'
        writer.replace('knowledge', '纠正文本')
        writer.replace('knowledge', '不应出现')
        assert '纠正文本' in await anext(stream)
        a.service.change(a.key['key_id'], status='revoked')
        last = await anext(stream)
        assert 'invalid_key' in last and '不应出现' not in last
        assert await anext(stream, None) is None

    asyncio.run(consume())
    a.service.interactive.settle(run_id, 'cancelled', 'cancelled', 'test')


def test_standalone_and_no_browser_privileges(api):
    a = api
    standalone = a.client.post(a.url, headers=a.headers, json={'question': '克重是多少？'})
    assert standalone.status_code == 200 and standalone.json()['request_id']
    assert a.ask(conversation_id=standalone.json()['conversation_id']).status_code == 404
    assert a.client.get('/api/v1/runs', headers=a.headers).status_code == 401
    assert a.client.post(a.url, headers={'Authorization': 'Bearer wrong'}, json=a.payload).status_code == 401
    assert a.admin.post(a.url, json=a.payload).status_code == 401
    assert a.admin.post(a.keys, json={'name': 'test'}, headers={'X-CSRF-Token': 'bad'}).status_code == 403
    invalid = a.client.post(a.url, json=a.payload, headers={'Authorization': 'Basic ' + a.key['api_key']})
    assert invalid.status_code == 401 and invalid.json()['request_id'] == 'first'
    assert a.client.post(a.url, headers=list(a.headers.items()) * 2, json=a.payload).status_code == 401


def test_aborted_turn_is_excluded_and_sse_replays_success(api):
    a = api
    launcher = a.service.interactive.launcher
    a.service.interactive.launcher = lambda *_: None
    item = a.service.submit(a.key, '中断的提问', 'alice', None, 'interrupted')
    a.service.interactive.settle(item['run_id'], 'interrupted', 'interrupted', 'internal error')
    def launch(manager, context):
        writer = ChatAnswerStream(a.repo, context.run_id)
        writer.reset('knowledge')
        writer.delta('knowledge', '克重')
        writer.replace('knowledge', '克重 220')
        launcher(manager, context)
    a.service.interactive.launcher = launch
    fields = {'conversation_id': item['conversation_id'], 'stream': True}
    result = a.ask(**fields)
    assert result.status_code == 200 and a.history == [[]]
    order = ['started', 'answer_reset', 'answer_delta', 'answer_done', 'completed']
    offsets = [result.text.index('event: ' + name) for name in order]
    assert offsets == sorted(offsets)
    assert '克重：220' in result.text
    assert a.ask(**fields).text == result.text
    assert a.ask(conversation_id=item['conversation_id']).json()['answer'] == '克重 220'
    assert a.history == [[]]


@pytest.fixture
def search(monkeypatch):
    calls = []

    def lookup(q):
        calls.append(q)
        return dict(query=q, provider='searxng', results=[dict(
            web_id='W1', title='趋势', url='https://example.com/fashion', snippet='天然纤维',
            source='example.com', published_at='2026', query='private query', internal='hidden')])

    monkeypatch.setattr('src.knowledge.web_search.search_web', lookup)
    monkeypatch.setattr('src.runtime.chat_response.web_response', lambda *args: ('外部资料 [W1]', {}))
    return calls


def test_web_permission_legacy_migration_and_replay(api, search):
    from src.runtime.published import PublishedService
    from src.runtime.interactive import request_fingerprint
    a = api
    assert a.key['allow_web_search'] is False
    original = a.ask().json()
    with a.repo._connection() as db:
        assert db.execute('SELECT request_hash FROM interactive_runs').fetchone()[0] == request_fingerprint(
            [a.payload['question'], None])
        db.execute('ALTER TABLE api_keys DROP COLUMN allow_web_search')
    app.state.published = PublishedService(a.service.interactive, a.systems)
    assert a.admin.get(a.keys).json()['items'][0]['allow_web_search'] is False
    assert a.ask(web_search=False).json() == original
    assert original['web_search_status'] == 'disabled' and not original['web_sources']
    for invalid in (1, 'true', None):
        assert a.ask(web_search=invalid).status_code == 422
    assert a.admin.patch(a.path, json={'allow_web_search': 'true'}).status_code == 422
    assert a.admin.post(a.keys, json={'name': '联网', 'allow_web_search': True}).json()['allow_web_search'] is True
    fields = dict(web_search=True, request_id='new', question='联网查趋势')
    for stream in (True, False):
        denied = a.ask(**fields, stream=stream)
        assert denied.status_code == 403 and denied.json()['error']['code'] == 'web_search_forbidden'
    assert len(a.history) == 1 and not search
    assert a.admin.patch(a.path, json={'allow_web_search': True}).json()['allow_web_search'] is True
    assert a.ask(web_search=True).status_code == 409
    result = a.ask(**fields).json()
    assert result['web_search_status'] == 'completed' and result['verified']
    assert len(result['sources']) == len(result['web_sources']) == 1
    assert result['web_sources'][0] == dict(web_id='W1', title='趋势', url='https://example.com/fashion',
                                             snippet='天然纤维', source='example.com', published_at='2026')
    replay = a.ask(**fields, stream=True).text
    assert 'private query' not in replay and 'hidden' not in replay and '"part": "web"' in replay
    assert json.loads(replay.split('event: completed\ndata: ')[1]) == result
    assert a.ask(**{**fields, 'web_search': False}).status_code == 409
    assert a.admin.patch(a.path, json={'allow_web_search': False}).json()['allow_web_search'] is False
    assert a.ask(**fields).status_code == 403
    assert len(search) == 1 and len(a.history) == 2


def test_web_each_turn_and_call_records(api, search):
    a = api
    a.admin.patch(a.path, json={'allow_web_search': True})
    first = a.ask(web_search=True).json()
    assert first['web_search_status'] == 'not_needed' and not search
    fields = dict(conversation_id=first['conversation_id'], question='联网看市场')
    assert a.ask(**fields, request_id='on', web_search=True).json()['web_search_status'] == 'completed'
    assert a.ask(**fields, request_id='off').json()['web_search_status'] == 'disabled'
    records = a.admin.get(a.path + '/calls').json()['items']
    assert [(x['web_search'], x['web_search_status']) for x in records] == [
        (False, 'disabled'), (True, 'completed'), (True, 'not_needed')]
    assert len(search) == 1


def test_web_permission_change_after_acceptance_does_not_cancel_turn(api, search):
    a = api
    a.admin.patch(a.path, json={'allow_web_search': True})
    launcher = a.service.interactive.launcher

    def change_after_reservation(manager, context):
        assert context.config_snapshot['_chat']['web_search_enabled']
        a.service.change(a.key['key_id'], allow_web_search=False)
        launcher(manager, context)

    a.service.interactive.launcher = change_after_reservation
    fields = dict(question='联网查趋势', web_search=True, stream=True)
    result = a.ask(**fields)
    assert 'event: completed' in result.text and len(search) == 1
    assert a.ask(**fields).status_code == 403
    assert a.ask(**fields, request_id='new').status_code == 403
    assert len(search) == 1


def test_web_permission_rechecked_at_reservation(api, monkeypatch, search):
    a = api
    a.admin.patch(a.path, json={'allow_web_search': True})
    submit = a.service.interactive.submit

    def change_before_reservation(*args, **kwargs):
        a.service.change(a.key['key_id'], allow_web_search=False)
        return submit(*args, **kwargs)

    monkeypatch.setattr(a.service.interactive, 'submit', change_before_reservation)
    response = a.ask(question='联网查趋势', web_search=True)
    assert response.status_code == 403 and not search and not a.history
    assert a.admin.get(a.path + '/stats').json()['total'] == 0


@pytest.mark.parametrize('outcome', ['unavailable', 'no_results', 'summary_failed'])
def test_web_degradation_and_safe_sse(api, search, monkeypatch, outcome):
    from src.knowledge.web_search import WebSearchUnavailableError
    from src.runtime.chat_response import WebResponseError
    a = api
    a.admin.patch(a.path, json={'allow_web_search': True})
    private = 'private http://127.0.0.1:8080/ settings.yml'

    def unavailable(*args):
        raise WebSearchUnavailableError(private)

    def summary_error(*args):
        raise WebResponseError(private)

    if outcome == 'unavailable':
        monkeypatch.setattr('src.knowledge.web_search.search_web', unavailable)
    elif outcome == 'no_results':
        monkeypatch.setattr('src.knowledge.web_search.search_web', lambda q: dict(provider='test', results=[], query=q))
    else:
        monkeypatch.setattr('src.runtime.chat_response.web_response', summary_error)
    fields = dict(question='联网看市场', web_search=True)
    result = a.ask(**fields).json()
    assert result['verified'] and '克重 220' in result['answer'] and result['sources']
    assert result['web_search_status'] == outcome
    assert bool(result['web_sources']) == (outcome == 'summary_failed')
    stream = a.ask(**fields, stream=True).text
    assert 'private' not in stream and '127.0.0.1' not in stream and 'settings.yml' not in stream
    assert json.loads(stream.split('event: completed\ndata: ')[1]) == result
    if outcome == 'unavailable':
        pure = a.ask(question='仅联网查趋势', web_search=True, request_id='pure').json()
        assert '未能获取实时信息' in pure['answer'] and not pure['verification_applicable']
        assert not pure['sources'] and not pure['web_sources']
