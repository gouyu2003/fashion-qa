"""Tests for the controlled ReAct protocol template, guards, /chat, and evaluation integration."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
import pytest

from test_protocol_runtime import workspace, instance
from backend.auth_store import AuthSettings, AuthStore
from src.evaluation.experiment_config import ExperimentConfig
from src.evaluation.experiment_methods import method_definition
from src.knowledge.store import KnowledgeStore
from src.runtime.chat_store import ChatStore
from src.runtime.interactive import InteractiveRuns
from src.runtime.context import build_v0_run_context
from src.runtime.protocols import parse_protocol, protocol_templates
from src.runtime.protocols_v2 import language_capabilities
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository


def _create_react_system(workspace, tmp_path, *, max_visits: int = 5):
    protocols, systems = workspace
    knowledge = KnowledgeStore()
    doc = knowledge.import_files(
        'fashion',
        'Fabrics',
        [('mf_301783.md', 'MF-301783 意大利炭蓝色纯棉府绸，克重 142 g/m2，100% 棉，可机洗。'.encode('utf-8'))],
    )
    spec = next(t['spec'] for t in protocol_templates() if t['template_id'] == 'react')
    spec = json.loads(json.dumps(spec))
    spec['stages'][0]['max_visits'] = max_visits
    protocol = protocols.save(dict(name='ReAct 协议', spec=spec))
    release = protocols.publish(protocol['protocol_id'], 1)

    expert = instance('expert', 'agent_0')
    expert.update(source_id=doc['source_id'], source_version=1, top_k=2)
    reviewer = instance('answer_validator', 'reviewer_0')
    item = systems.create(dict(
        name='ReAct 测试系统',
        agents=[expert, reviewer],
        protocol_ref=dict(protocol_id=release['protocol_id'], version='v1'),
        protocol_bindings={'agent': ['agent_0'], 'reviewer': ['reviewer_0']},
    ))
    assert not item['draft']['snapshot']['configuration_errors']
    return item


def test_react_template_and_contract():
    caps = language_capabilities()['2']
    assert 'react' in caps['family_kinds']
    assert caps['family_kinds']['react'] == ['react', 'review']
    tpl = next(t for t in protocol_templates() if t['template_id'] == 'react')
    parsed = parse_protocol(tpl['spec'])
    assert parsed.family == 'react'

    bad = json.loads(json.dumps(tpl['spec']))
    bad['slots']['agent']['maximum'] = 2
    with pytest.raises(ValueError, match='最多绑定一个实例'):
        parse_protocol(bad)


def test_react_loop_with_web_search_and_isolation(workspace, tmp_path, monkeypatch):
    item = _create_react_system(workspace, tmp_path)
    web_queries = []
    monkeypatch.setattr(
        'src.knowledge.web_search.search_web',
        lambda q: web_queries.append(q) or {
            'provider': 'searxng',
            'query': q,
            'results': [{'title': 'Pantone 2027 SS', 'url': 'https://example.com/pantone', 'snippet': 'Cool tones lead 2027 SS.', 'source': 'bing'}],
        },
    )

    llm_prompts = []

    class FakeChat:
        def invoke(self, prompt, **kwargs):
            llm_prompts.append(prompt)
            if '"stage": "react"' in prompt:
                idx = sum('"stage": "react"' in p for p in llm_prompts)
                if idx == 1:
                    payload = {'thought': '先查本地炭蓝府绸面料。', 'action': 'local_search', 'query': 'MF-301783 炭蓝纯棉府绸', 'keywords': ['MF-301783'], 'summary': ''}
                elif idx == 2:
                    payload = {'thought': '再联网查 Pantone 2027 流行色。', 'action': 'web_search', 'query': 'Pantone 2027 春夏流行色', 'keywords': [], 'summary': ''}
                else:
                    payload = {'thought': '本地与外部证据齐全。', 'action': 'finish', 'query': '', 'keywords': [], 'summary': '本地查到 MF-301783；外部查到 Pantone 2027 春夏信息。'}
                return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False), usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})
            refs = [json.loads(r) for r in re.findall(r'可直接复制的引用：(\{[^\n]+\})', prompt)]
            return SimpleNamespace(
                content=json.dumps({'answer': '推荐 MF-301783 炭蓝纯棉府绸。', 'verified': True, 'failure_type': 'none', 'supporting_evidence': refs, 'verification_note': '本地面料卡依据充分。'}),
                usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15},
            )

    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda config: FakeChat())

    context = build_v0_run_context('查 Pantone 2027 流行色并选本地面料', entrypoint='api', system_id=item['system_id'], draft_revision=1)
    context = context.model_copy(update={'config_snapshot': {**context.config_snapshot, '_web_search_enabled': True}})
    detail = RunService(SQLiteRunRepository(tmp_path / 'runs.sqlite3')).run(context)

    assert detail.run.status == 'completed', detail.run.error
    final = detail.run.final_state
    assert web_queries == ['Pantone 2027 春夏流行色']
    assert final['verified'] is True
    assert len(final['supporting_evidence']) == 1
    assert final['supporting_evidence'][0]['filename'] == 'mf_301783.md'
    assert [w['web_id'] for w in final['web_evidence']] == ['W1']
    react_calls = [c for c in final['protocol_calls'].values() if c['kind'] == 'react']
    assert len(react_calls) == 3


def test_react_blocks_web_search_when_disabled(workspace, tmp_path, monkeypatch):
    item = _create_react_system(workspace, tmp_path)
    monkeypatch.setattr(
        'src.knowledge.web_search.search_web',
        lambda q: (_ for _ in ()).throw(AssertionError('web search must not execute when disabled')),
    )
    step = 0

    class FakeChat:
        def invoke(self, prompt, **kwargs):
            nonlocal step
            if '"stage": "react"' in prompt:
                step += 1
                payload = (
                    {'thought': '尝试联网。', 'action': 'web_search', 'query': 'Pantone 2027', 'keywords': [], 'summary': ''}
                    if step == 1 else
                    {'thought': '联网不可用，结束。', 'action': 'finish', 'query': '', 'keywords': [], 'summary': '未查到。'}
                )
                return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False), usage_metadata=None)
            return SimpleNamespace(content=json.dumps({'answer': '', 'verified': False, 'failure_type': 'insufficient', 'supporting_evidence': [], 'verification_note': '不足。'}), usage_metadata=None)

    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda config: FakeChat())
    context = build_v0_run_context('Q', entrypoint='api', system_id=item['system_id'], draft_revision=1)
    detail = RunService(SQLiteRunRepository(tmp_path / 'runs.sqlite3')).run(context)
    assert detail.run.status == 'completed'
    assert detail.run.final_state.get('web_evidence', []) == []
    react_calls = sorted([c for c in detail.run.final_state['protocol_calls'].values() if c['kind'] == 'react'], key=lambda c: c['round'])
    assert '联网搜索未开启' in react_calls[0]['output']['observation']


def test_react_duplicate_query_and_max_visits_on_limit_review(workspace, tmp_path, monkeypatch):
    item = _create_react_system(workspace, tmp_path, max_visits=2)

    class LoopChat:
        def invoke(self, prompt, **kwargs):
            if '"stage": "react"' in prompt:
                return SimpleNamespace(
                    content=json.dumps({'thought': '继续搜', 'action': 'local_search', 'query': 'MF-301783', 'keywords': ['棉'], 'summary': ''}),
                    usage_metadata=None,
                )
            refs = [json.loads(r) for r in re.findall(r'可直接复制的引用：(\{[^\n]+\})', prompt)]
            return SimpleNamespace(
                content=json.dumps({'answer': '已达到步数上限并完成审核。', 'verified': bool(refs), 'failure_type': 'none' if refs else 'insufficient', 'supporting_evidence': refs, 'verification_note': 'done'}),
                usage_metadata=None,
            )

    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda config: LoopChat())
    context = build_v0_run_context('MF-301783 是什么材质', entrypoint='api', system_id=item['system_id'], draft_revision=1)
    detail = RunService(SQLiteRunRepository(tmp_path / 'runs.sqlite3')).run(context)
    assert detail.run.status == 'completed'
    assert detail.run.final_state['termination_reason'] == 'max_visits'
    react_calls = sorted([c for c in detail.run.final_state['protocol_calls'].values() if c['kind'] == 'react'], key=lambda c: c['round'])
    assert len(react_calls) == 2
    assert react_calls[1]['output']['observation'].startswith('跳过重复检索：')
    assert detail.run.final_state['verified'] is True


@pytest.mark.parametrize('transport', ['chat', 'published', 'offline', 'unavailable', 'empty'])
def test_chat_with_react_skips_duplicate_posthoc_web_search(workspace, tmp_path, monkeypatch, transport):
    item = _create_react_system(workspace, tmp_path)
    workspace[1].publish(item['system_id'], 1)
    repository = SQLiteRunRepository(tmp_path / 'runs.sqlite3')
    service = RunService(repository)
    manager = InteractiveRuns(repository, launcher=lambda *args: None)
    owner = AuthStore(repository, AuthSettings(False, frozenset())).initialize()
    store = ChatStore(repository, manager, workspace[1], owner)
    store.initialize()
    conv = store.create({'system_id': item['system_id'], 'system_version': 'v1'}, 'ws-react')

    web_calls = []
    monkeypatch.setattr(
        'src.knowledge.web_search.search_web',
        lambda q: web_calls.append(q) or {
            'provider': 'searxng',
            'query': q,
            'results': [{'title': 'Recycled Lyocell Cert', 'url': 'https://example.com/cert', 'snippet': 'OEKO-TEX and FSC.', 'source': 'bing'}],
        },
    )
    monkeypatch.setattr(
        'src.runtime.chat_context.resolve_context',
        lambda chat, q, usage: {
            'intent': 'knowledge',
            'resolved_question': q,
            'knowledge_question': q,
            'general_question': '',
            'clarification': '',
            'needs_web_search': transport in ('chat', 'published'),
            'web_query': 'recycled lyocell certification',
            'alignment_applied': True,
            'aligned_queries': ['MF-301783'],
            'alignment_note': '已对齐面料库字段。',
            'context_status': 'resolved',
            'prompt_version': 'chat-context-v6',
        },
    )
    monkeypatch.setattr(
        'src.runtime.chat_response.web_response',
        lambda chat, q, web_results, knowledge_ctx, usage: (f'外部来源 [{web_results[0]["web_id"]}] 显示 OEKO-TEX 与 FSC。', {}),
    )

    step = 0

    class ChatModel:
        def invoke(self, prompt, **kwargs):
            nonlocal step
            if '"stage": "react"' in prompt:
                step += 1
                if step == 1:
                    payload = {'thought': '查本地。', 'action': 'local_search', 'query': 'MF-301783', 'keywords': ['MF-301783'], 'summary': ''}
                elif step == 2:
                    payload = {'thought': '联网查认证。', 'action': 'web_search', 'query': 'recycled lyocell certification', 'keywords': [], 'summary': ''}
                else:
                    payload = {'thought': '汇总。', 'action': 'finish', 'query': '', 'keywords': [], 'summary': 'done'}
                return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False), usage_metadata=None)
            refs = [json.loads(r) for r in re.findall(r'可直接复制的引用：(\{[^\n]+\})', prompt)]
            return SimpleNamespace(
                content=json.dumps({'answer': '本地首选 MF-301783。', 'verified': True, 'failure_type': 'none', 'supporting_evidence': refs, 'verification_note': 'verified'}),
                usage_metadata=None,
            )

    monkeypatch.setattr('src.agents.answer_validator.default_llm', lambda config: ChatModel())

    question = '查再生莱赛尔环保认证并结合本地库选料'
    if transport == 'chat':
        pending = store.send(conv['conversation_id'], question, 'req-react-1', web_search=True)
    else:
        from src.runtime.published import PublishedService
        from src.knowledge.web_search import WebSearchError
        published = PublishedService(manager, workspace[1])
        key = published.create(item['system_id'], 'v1', 'test', None, owner, allow_web_search=True)
        if transport in ('unavailable', 'empty'):
            def lookup(q):
                web_calls.append(q)
                if transport == 'unavailable':
                    raise WebSearchError('private diagnostic')
                return dict(provider='test', query=q, results=[])
            monkeypatch.setattr('src.knowledge.web_search.search_web', lookup)
        pending = published.submit(key, question, 'alice', None, 'req-react-1', web_search=transport != 'offline')
    detail = service.run(repository.get_run(pending['run_id']).context, prepared=True)
    assert detail.run.status == 'completed', detail.run.error
    state = detail.run.final_state
    if transport == 'offline':
        assert not web_calls and state['chat_context']['web_search_status'] == 'disabled'
        return
    # ReAct already performed web_search once inside the protocol graph; no duplicate post-hoc search_web call.
    assert web_calls == ['recycled lyocell certification']
    kinds = [p['kind'] for p in detail.run.final_state['response_parts']]
    assert kinds == ['knowledge', 'web']
    assert detail.run.final_state['verified'] is True
    if transport in ('unavailable', 'empty'):
        assert state['chat_context']['web_search_status'] == ('no_results' if transport == 'empty' else 'unavailable')
        assert not state['web_evidence'] and 'private diagnostic' not in state['answer']
        return
    assert state['chat_context']['web_search_status'] == 'completed'
    assert [w['web_id'] for w in detail.run.final_state['web_evidence']] == ['W1']


def test_react_evaluation_method_definition():
    cfg = ExperimentConfig(
        dataset='unused',
        split_directory='unused',
        output='unused',
        methods=['react'],
        react_steps=3,
    )
    defn = method_definition(cfg, 'react')
    assert defn['snapshot']['protocol_document']['spec']['family'] == 'react'
    assert defn['snapshot']['protocol_document']['spec']['stages'][0]['max_visits'] == 4
