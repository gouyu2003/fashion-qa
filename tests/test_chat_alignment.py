"""Offline tests for query translation and knowledge-profile alignment in chat and planner."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.auth_store import AuthSettings, AuthStore
from src.agents.planner import build_prompt
from src.knowledge.store import KnowledgeStore
from src.llm_usage import LLMUsageCollector
from src.runtime.chat_context import POLICY_VERSION, PROMPT_VERSION, context_config, resolve_context, system_scope
from src.runtime.chat_response import knowledge_part
from src.runtime.chat_store import ChatStore
from src.runtime.interactive import InteractiveRuns
from src.runtime.service import RunService, _build_default_graph
from src.runtime.sqlite_repository import SQLiteRunRepository
from src.runtime.system_store import SystemStore

FASHION_MATERIALS_DIR = Path(__file__).resolve().parents[1] / 'data' / 'fashion-demo' / 'materials'


def _setup_fashion_chat(tmp_path, monkeypatch, *, workflow_id='multi_hop_qa_fixed', retrieval_mode='bm25'):
    monkeypatch.setenv('MAQA_KNOWLEDGE_DIR', str(tmp_path / 'knowledge'))
    monkeypatch.setenv('MAQA_SYSTEMS_DIR', str(tmp_path / 'systems'))
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '1')

    knowledge = KnowledgeStore()
    files = [(p.name, p.read_bytes()) for p in sorted(FASHION_MATERIALS_DIR.glob('*.md'))]
    imported = knowledge.import_files('local', '服装面料库', files, report_version=True)

    repository = SQLiteRunRepository(tmp_path / 'runs.sqlite3')
    service = RunService(repository)
    manager = InteractiveRuns(repository, launcher=lambda *args: None)
    systems = SystemStore()
    system = systems.create({
        'name': '服装面料选择专家',
        'description': '面向服装设计的面料选择系统',
        'workflow_id': workflow_id,
        'source_id': imported['source_id'],
        'source_version': imported['import_version'],
        'retrieval_mode': retrieval_mode,
    })
    owner = AuthStore(repository, AuthSettings(False, frozenset())).initialize()
    chat = ChatStore(repository, manager, systems, owner)
    chat.initialize()
    return SimpleNamespace(chat=chat, repository=repository, service=service, systems=systems, system=system, source=imported)


def test_system_scope_exposes_compact_profile_without_paths_or_prompts(tmp_path, monkeypatch):
    env = _setup_fashion_chat(tmp_path, monkeypatch)
    conv = env.chat.create({'system_id': env.system['system_id'], 'draft_revision': 1}, 'scope-1')
    scope = system_scope(conv['config_snapshot'])

    assert len(scope['sources']) == 1
    profile = scope['sources'][0]['profile']
    assert '成分' in profile['dimensions']
    assert any(t['title'] == '模拟面料卡-FAB-002' for t in profile['topics'])
    serialized = json.dumps(scope, ensure_ascii=False)
    assert 'resolved_path' not in serialized
    assert str(tmp_path) not in serialized


def test_v5_context_validation_and_planner_prompt_injection(tmp_path, monkeypatch):
    env = _setup_fashion_chat(tmp_path, monkeypatch, retrieval_mode='bm25')
    conv = env.chat.create({'system_id': env.system['system_id'], 'draft_revision': 1}, 'align-1')
    assert conv['chat_policy_version'] == POLICY_VERSION == 'chat-hybrid-v6'

    captured_prompts = {'context': [], 'planner': [], 'validator': []}

    class StubModel:
        def __init__(self, cfg):
            self.cfg = cfg

        def invoke(self, prompt):
            if '会话上下文解析与分流器' in prompt:
                captured_prompts['context'].append(prompt)
                payload = {
                    'intent': 'standalone',
                    'resolved_question': '我想设计一款体现少女感的春夏连衣裙，推荐用什么面料？',
                    'knowledge_question': '我想设计一款体现少女感的春夏连衣裙，推荐用什么面料？',
                    'general_question': '',
                    'clarification': '',
                    'used_message_ids': [],
                    'alignment_applied': True,
                    'aligned_queries': [
                        '轻薄 透感 柔软 垂感 面料',
                        '白色 乳白色 2027 春夏趋势',
                    ],
                    'alignment_note': '将“少女感”翻译为轻薄透感、柔软垂坠材质与浅色春夏趋势维度',
                }
            elif 'sub_questions' in prompt:
                captured_prompts['planner'].append(prompt)
                payload = {
                    'sub_questions': [
                        {'id': 'sq_1', 'question': '查找轻薄、柔软、垂感或透感适合春夏的面料卡', 'keywords': ['轻薄', '柔软', '垂感', '透感'], 'depends_on': []},
                        {'id': 'sq_2', 'question': '查找2027春夏趋势与白色乳白色关键色', 'keywords': ['2027 春夏', '乳白色', '白色'], 'depends_on': []},
                    ],
                    'retrieval_strategy': 'sequential',
                }
            else:
                captured_prompts['validator'].append(prompt)
                # Extract first two chunk_ids present in validator evidence prompt to verify real BM25 hits.
                import re
                chunks = re.findall(r'\[(sq_\d+)\].*?\n(?:.*?\n)*?.*?chunk_id=([0-9a-f]+)', prompt)
                sq_ids = re.findall(r'\[(sq_\d+)\]', prompt)
                first_chunk = re.search(r'chunk_id=([0-9a-f]+)', prompt)
                supporting = [{'sq_id': sq_ids[0], 'chunk_id': first_chunk.group(1)}] if sq_ids and first_chunk else []
                payload = {
                    'answer': '推荐 FAB-002（莱赛尔棉斜纹，柔软垂感好）或 FAB-003（轻薄棉平纹，110 g/m² 透感偏高）。',
                    'verified': bool(supporting),
                    'failure_type': 'none' if supporting else 'insufficient',
                    'insufficient_sq_ids': [],
                    'retrieval_supplement_request': None,
                    'conflict_flag': False,
                    'conflict_note': '',
                    'conflict_pairs': [],
                    'supporting_evidence': supporting,
                    'verification_note': '命中 FAB-002 与 FAB-003 原文规格。',
                }
            return SimpleNamespace(
                content=json.dumps(payload, ensure_ascii=False),
                usage_metadata={'input_tokens': 20, 'output_tokens': 10, 'total_tokens': 30},
            )

    monkeypatch.setattr('src.llm.build_chat_model', lambda cfg: StubModel(cfg))
    submitted = env.chat.send(conv['conversation_id'], '我想设计一款体现少女感的春夏连衣裙，推荐用什么面料？', 'msg-1')
    ctx = env.repository.get_run(submitted['run_id']).context
    detail = env.service.run(ctx, prepared=True)

    state = detail.run.final_state
    assert detail.run.status == 'completed'
    assert state['verified'] is True
    assert state['chat_context']['policy_version'] == 'chat-hybrid-v6'
    assert state['chat_context']['prompt_version'] == PROMPT_VERSION == 'chat-context-v6'
    assert state['chat_context']['alignment_applied'] is True
    assert len(state['chat_context']['aligned_queries']) == 2
    assert 'dimensions' in captured_prompts['context'][0]
    assert '本轮需求翻译线索' in captured_prompts['planner'][0]
    assert '轻薄 透感 柔软 垂感 面料' in captured_prompts['planner'][0]
    retrieved_files = {c['filename'] for g in state['evidence_chunks'] for c in g['chunks']}
    assert '04-模拟面料卡-FAB-002.md' in retrieved_files or '05-模拟面料卡-FAB-003.md' in retrieved_files


def test_alignment_validator_rejects_alignment_without_knowledge_or_queries():
    chat = {
        'history': [],
        'has_history': False,
        'config': {
            'policy_version': POLICY_VERSION,
            'prompt_version': PROMPT_VERSION,
            'instructions': 'test',
            'system_scope': {'name': 'demo', 'agents': [], 'sources': []},
            'model_config': {'model_name': 'stub', 'max_tokens': 1024},
        },
    }
    # Invalid alignment_applied=True with empty aligned_queries should fail validation after retries.
    bad_json = json.dumps({
        'intent': 'standalone',
        'resolved_question': '体现少女感',
        'knowledge_question': '体现少女感',
        'general_question': '',
        'clarification': '',
        'used_message_ids': [],
        'alignment_applied': True,
        'aligned_queries': [],
        'alignment_note': '',
    })
    from src.runtime.chat_context import ContextResolutionError
    import unittest.mock as mock

    stub = SimpleNamespace(invoke=lambda _prompt: SimpleNamespace(
        content=bad_json, usage_metadata={'input_tokens': 1, 'output_tokens': 1, 'total_tokens': 2}
    ))
    with mock.patch('src.llm.build_chat_model', return_value=stub):
        with pytest.raises(ContextResolutionError):
            resolve_context(chat, '体现少女感', LLMUsageCollector())


def test_alignment_injects_into_plannerless_protocol_and_direct_planner_prompt(tmp_path, monkeypatch):
    env = _setup_fashion_chat(tmp_path, monkeypatch)
    conv = env.chat.create({'system_id': env.system['system_id'], 'draft_revision': 1}, 'lead-1')
    snapshot = deepcopy(conv['config_snapshot'])
    # Simulate a schema v3 lead-style snapshot without a planner agent.
    expert = deepcopy(snapshot['agents']['answer_validator_v0'])
    expert['role'] = 'expert'
    snapshot['agents'] = {'lead_v0': {**expert, 'role': 'lead'}, 'expert_1': expert}
    snapshot['agent_types'] = {'lead_v0': 'lead', 'expert_1': 'expert'}
    snapshot['_chat'] = {'config': context_config(snapshot)}
    snapshot['_chat_resolution'] = {
        'alignment_applied': True,
        'aligned_queries': ['轻薄 透感 白色'],
        'alignment_note': '映射少女感至材质与色彩',
    }
    captured = {}
    monkeypatch.setattr('src.runtime.protocol_runtime.build_protocol_graph', lambda ctx, _: captured.setdefault('agents', ctx.config_snapshot['agents']))
    from src.runtime.models import RunContext
    ctx = RunContext(run_id='r1', entrypoint='api', question='q', workflow_id='lead', method_id='lead',
                     protocol_id='lead', model_name='stub', code_version='v', config_snapshot={**snapshot, 'schema_version': '3'})
    _build_default_graph(ctx, LLMUsageCollector())
    assert '本轮需求翻译线索' in captured['agents']['lead_v0']['model_config']['system_prompt']
    assert '本轮需求翻译线索' in captured['agents']['expert_1']['model_config']['system_prompt']

    direct_prompt = build_prompt(
        {'question': '体现少女感', 'aligned_queries': ['轻薄 柔软'], 'alignment_note': '映射到克重与手感'},
        'system',
    )
    assert '需求翻译与知识库对齐线索' in direct_prompt
    assert '轻薄 柔软' in direct_prompt


def test_knowledge_part_mentions_alignment_note_when_not_found():
    part = knowledge_part({
        'verified': False,
        'failure_type': 'insufficient',
        'chat_context': {'alignment_applied': True, 'alignment_note': '已将防火需求映射到耐高温纤维与国标维度'},
    })
    assert '需求翻译' in part['content']
    assert '没有找到' in part['content']
