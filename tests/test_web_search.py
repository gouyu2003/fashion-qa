"""Offline tests for pluggable web search adapters and chat evidence isolation."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from backend.auth_store import AuthSettings, AuthStore
from backend.member_views import answer_view
from src.knowledge.store import KnowledgeStore
from src.knowledge.web_search import (
    WebSearchError,
    WebSearchUnavailableError,
    resolve_provider,
    search_web,
)
from src.runtime.chat_context import POLICY_VERSION, PROMPT_VERSION
from src.runtime.chat_store import ChatStore
from src.runtime.interactive import InteractiveRuns
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository
from src.runtime.system_store import SystemStore

FASHION_MATERIALS_DIR = Path(__file__).resolve().parents[1] / 'data' / 'fashion-demo' / 'materials'


def test_searxng_adapter_normalizes_and_filters_unsafe_urls(monkeypatch):
    monkeypatch.setenv('MAQA_WEB_SEARCH_PROVIDER', 'searxng')
    monkeypatch.setenv('SEARXNG_BASE_URL', 'http://127.0.0.1:8080')
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured['url'] = str(request.url)
        return httpx.Response(200, json={
            'results': [
                {'title': '2027 春夏可持续面料趋势', 'url': 'https://example.com/trend', 'content': '天丝莱赛尔与生物基纤维成为核心方向。', 'engine': 'bing'},
                {'title': '恶意链接', 'url': 'javascript:alert(1)', 'content': 'should be dropped', 'engine': 'bing'},
                {'title': '重复链接', 'url': 'https://example.com/trend', 'content': 'duplicate', 'engine': 'baidu'},
                {'title': '巴斯夫再生尼龙', 'url': 'http://example.org/nylon', 'content': '再生锦纶环保标准更新。', 'engines': ['baidu', 'sogou']},
            ]
        })

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = search_web('  2027   春夏面料趋势  ', max_results=5, client=client)
    assert 'format=json' in captured['url']
    assert res['provider'] == 'searxng'
    assert len(res['results']) == 2
    assert res['results'][0]['web_id'] == 'W1'
    assert res['results'][0]['url'] == 'https://example.com/trend'
    assert res['results'][1]['source'] == 'baidu, sogou'


def test_web_search_respects_offline_disable_and_http_403(monkeypatch):
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '1')
    monkeypatch.setenv('MAQA_WEB_SEARCH_PROVIDER', 'searxng')
    with pytest.raises(WebSearchUnavailableError):
        search_web('test query')

    def forbidden(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text='Forbidden')

    with pytest.raises(WebSearchError, match='JSON'):
        search_web('test query', client=httpx.Client(transport=httpx.MockTransport(forbidden)))

    monkeypatch.setenv('MAQA_WEB_SEARCH_PROVIDER', '')
    monkeypatch.delenv('SEARXNG_BASE_URL', raising=False)
    monkeypatch.setenv('BOCHA_API_KEY', 'bocha-test-key')
    assert resolve_provider() == 'bocha'


def _setup_chat(tmp_path, monkeypatch, *, verified: bool, failure_type: str = 'none'):
    monkeypatch.setenv('MAQA_KNOWLEDGE_DIR', str(tmp_path / 'knowledge'))
    monkeypatch.setenv('MAQA_SYSTEMS_DIR', str(tmp_path / 'systems'))
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '1')

    knowledge = KnowledgeStore()
    files = [(p.name, p.read_bytes()) for p in sorted(FASHION_MATERIALS_DIR.glob('*.md'))[:2]]
    imported = knowledge.import_files('local', '服装面料库', files, report_version=True)

    class StaticGraph:
        def stream(self, state, **kwargs):
            yield {'type': 'updates', 'data': {'answer_validator_v0': {
                'answer': '本地面料卡：FAB-001 为棉混纺府绸。' if verified else '',
                'verified': verified,
                'failure_type': failure_type,
                'supporting_evidence': [{'sq_id': 'sq_1', 'source_title': '02-模拟面料卡-FAB-001.md', 'text': '65% 棉'}] if verified else [],
                'verification_note': '已核验' if verified else '本地知识库无相关依据',
            }}}

    repository = SQLiteRunRepository(tmp_path / 'runs.sqlite3')
    service = RunService(repository, graph_factory=lambda _usage: StaticGraph())
    manager = InteractiveRuns(repository, launcher=lambda *args: None)
    systems = SystemStore()
    system = systems.create({
        'name': '面料选择专家',
        'description': '测试系统',
        'workflow_id': 'multi_hop_qa_fixed',
        'source_id': imported['source_id'],
        'source_version': imported['import_version'],
    })
    owner = AuthStore(repository, AuthSettings(False, frozenset())).initialize()
    chat = ChatStore(repository, manager, systems, owner)
    chat.initialize()
    return SimpleNamespace(chat=chat, repository=repository, service=service, system=system)


def test_web_search_triggers_on_insufficient_only_when_enabled_and_isolates_verified(tmp_path, monkeypatch):
    env = _setup_chat(tmp_path, monkeypatch, verified=False, failure_type='insufficient')
    conv = env.chat.create({'system_id': env.system['system_id'], 'draft_revision': 1}, 'ws-1')
    web_calls = []

    def fake_search(query, **_kwargs):
        web_calls.append(query)
        return {
            'query': query,
            'provider': 'searxng',
            'fetched_at': '2026-12-15T00:00:00+00:00',
            'results': [
                {'web_id': 'W1', 'title': '阻燃芳纶行业标准', 'url': 'https://example.com/aramid',
                 'snippet': '间位芳纶极限氧指数大于28%，常用于阻燃防护服。', 'source': 'bing', 'published_at': '', 'query': query},
            ],
        }

    monkeypatch.setattr('src.knowledge.web_search.search_web', fake_search)

    class StubModel:
        def __init__(self, cfg):
            self.prompt = cfg['model_config']['system_prompt']

        def invoke(self, prompt):
            if '会话上下文解析与分流器' in prompt:
                return SimpleNamespace(content=json.dumps({
                    'intent': 'standalone',
                    'resolved_question': '有没有耐高温阻燃的芳纶特种防护服面料？',
                    'knowledge_question': '有没有耐高温阻燃的芳纶特种防护服面料？',
                    'general_question': '',
                    'clarification': '',
                    'used_message_ids': [],
                    'alignment_applied': False,
                    'aligned_queries': [],
                    'alignment_note': '',
                    'needs_web_search': False,
                    'web_query': '',
                }), usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})
            return SimpleNamespace(content=json.dumps({
                'answer': '据外部检索，间位芳纶极限氧指数大于 28%，常用于阻燃防护服 [W1]。',
            }), usage_metadata={'input_tokens': 15, 'output_tokens': 10, 'total_tokens': 25})

    monkeypatch.setattr('src.llm.build_chat_model', lambda cfg: StubModel(cfg))

    # 1) Default OFF: even when insufficient, web_search must NOT fire.
    off_sub = env.chat.send(conv['conversation_id'], '有没有耐高温阻燃的芳纶特种防护服面料？', 'off-1')
    off_detail = env.service.run(env.repository.get_run(off_sub['run_id']).context, prepared=True)
    assert web_calls == []
    assert off_detail.run.final_state['web_evidence'] == []
    assert off_detail.run.final_state['chat_context']['web_search_status'] == 'disabled'
    assert [p['kind'] for p in off_detail.run.final_state['response_parts']] == ['knowledge']

    # 2) Toggled ON: insufficient triggers web_search and preserves verified=False.
    on_sub = env.chat.send(conv['conversation_id'], '有没有耐高温阻燃的芳纶特种防护服面料？', 'on-1', web_search=True)
    on_detail = env.service.run(env.repository.get_run(on_sub['run_id']).context, prepared=True)
    state = on_detail.run.final_state
    assert state['chat_context']['web_search_status'] == 'completed'
    assert len(web_calls) == 1
    assert state['verified'] is False
    assert state['verification_applicable'] is True
    assert state['supporting_evidence'] == []
    assert [p['kind'] for p in state['response_parts']] == ['knowledge', 'web']
    assert '联网补充' in state['answer']
    assert state['web_evidence'][0]['url'] == 'https://example.com/aramid'
    assert state['chat_context']['policy_version'] == POLICY_VERSION
    assert state['chat_context']['prompt_version'] == PROMPT_VERSION

    member = answer_view(state)
    assert member['web_evidence'][0]['web_id'] == 'W1'


def test_verified_local_knowledge_skips_web_search_unless_explicitly_requested(tmp_path, monkeypatch):
    env = _setup_chat(tmp_path, monkeypatch, verified=True, failure_type='none')
    conv = env.chat.create({'system_id': env.system['system_id'], 'draft_revision': 1}, 'ws-2')
    web_calls = []
    monkeypatch.setattr('src.knowledge.web_search.search_web', lambda q, **_k: web_calls.append(q))

    class StubModel:
        def invoke(self, _prompt):
            return SimpleNamespace(content=json.dumps({
                'intent': 'standalone',
                'resolved_question': 'FAB-001 的成分是什么？',
                'knowledge_question': 'FAB-001 的成分是什么？',
                'general_question': '',
                'clarification': '',
                'used_message_ids': [],
                'needs_web_search': False,
                'web_query': '',
            }), usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})

    monkeypatch.setattr('src.llm.build_chat_model', lambda _cfg: StubModel())
    sub = env.chat.send(conv['conversation_id'], 'FAB-001 的成分是什么？', 'verified-on', web_search=True)
    detail = env.service.run(env.repository.get_run(sub['run_id']).context, prepared=True)
    assert web_calls == []
    assert detail.run.final_state['verified'] is True
    assert [p['kind'] for p in detail.run.final_state['response_parts']] == ['knowledge']
