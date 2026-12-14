"""Compare v4 baseline vs v5 profile-aligned chat/planner behavior on fashion QA cases."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv

from backend.auth_store import AuthSettings, AuthStore
from src.knowledge.profile import compact_profile_for_prompt, load_or_build_profile
from src.knowledge.store import KnowledgeStore
from src.runtime import chat_context as cc
from src.runtime.chat_store import ChatStore
from src.runtime.interactive import InteractiveRuns
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository
from src.runtime.system_store import SystemStore


def _prepare_source(knowledge: KnowledgeStore, source_id: str | None, version: int | None) -> tuple[str, int]:
    if source_id:
        resolved = knowledge.resolve('local', source_id, version)
        return resolved['source_id'], resolved['version']
    materials_dir = PROJECT_ROOT / 'data' / 'fashion-demo' / 'materials'
    files = [(p.name, p.read_bytes()) for p in sorted(materials_dir.glob('*.md'))]
    imported = knowledge.import_files('local', '服装面料演示库', files, report_version=True)
    return imported['source_id'], imported['import_version']


def _run_mode(
    mode: str,
    cases: list[dict[str, Any]],
    *,
    source_id: str,
    source_version: int,
    workflow_id: str,
    retrieval_mode: str,
    knowledge_dir: Path,
    work_dir: Path,
) -> list[dict[str, Any]]:
    os.environ['MAQA_KNOWLEDGE_DIR'] = str(knowledge_dir)
    os.environ['MAQA_SYSTEMS_DIR'] = str(work_dir / f'systems_{mode}')
    repository = SQLiteRunRepository(work_dir / f'runs_{mode}.sqlite3')
    service = RunService(repository)
    manager = InteractiveRuns(repository, launcher=lambda *args: None)
    systems = SystemStore()
    system = systems.create({
        'name': f'服装面料专家-{mode}',
        'description': '对齐评测系统',
        'workflow_id': workflow_id,
        'source_id': source_id,
        'source_version': source_version,
        'retrieval_mode': retrieval_mode,
    })
    owner = AuthStore(repository, AuthSettings(False, frozenset())).initialize()
    chat = ChatStore(repository, manager, systems, owner)
    chat.initialize()

    original_policy = cc.POLICY_VERSION
    original_prompt = cc.PROMPT_VERSION
    original_instructions = cc.INSTRUCTIONS
    original_scope = cc.system_scope
    try:
        if mode == 'baseline_v4':
            cc.POLICY_VERSION = 'chat-hybrid-v4'
            cc.PROMPT_VERSION = 'chat-context-v4'
            cc.INSTRUCTIONS = (
                cc.INSTRUCTIONS.split('\n5. 需求翻译与知识库粒度对齐')[0]
                + '\nintent 只能取 standalone、followup、formatting 或 clarification 中的一个。知识库或通用回答类型由下面两个待答问题字段表达。\n'
                '只输出 JSON：{"intent":"standalone|followup|formatting|clarification","resolved_question":"完整请求",'
                '"knowledge_question":"...","general_question":"...","clarification":"...","used_message_ids":["..."]}。\n'
                '澄清时只填写 clarification，三个问题字段都为空；其他情况 clarification 为空，至少一种待答问题非空。\n'
                'used_message_ids 只能引用实际提供的消息 ID。不要输出思维过程。'
            )
            # Simulate v4 context without profile summary/translation rules.
            def legacy_scope(snapshot):
                base = original_scope(snapshot)
                for src in base.get('sources', []):
                    src.pop('profile', None)
                return base
            cc.system_scope = legacy_scope

        results = []
        for idx, case in enumerate(cases, 1):
            conv = chat.create({'system_id': system['system_id'], 'draft_revision': 1}, f'{mode}-{idx}')
            submitted = chat.send(conv['conversation_id'], case['question'], f'{mode}-msg-{idx}')
            ctx = repository.get_run(submitted['run_id']).context
            detail = service.run(ctx, prepared=True)
            state = detail.run.final_state or {}
            ctx_info = state.get('chat_context') or {}
            routed_knowledge = bool(ctx_info.get('knowledge_question'))
            retrieved_files = sorted({
                chunk.get('filename') or chunk.get('source_title', '')
                for group in state.get('evidence_chunks') or []
                for chunk in group.get('chunks') or []
                if chunk.get('filename') or chunk.get('source_title')
            })
            expected_files = set(case.get('expected_files') or [])
            file_hit = (not expected_files) or bool(expected_files & set(retrieved_files))
            answer_text = state.get('answer') or ''
            expected_terms = case.get('expected_terms') or []
            term_hits = [t for t in expected_terms if t.casefold() in answer_text.casefold()]
            results.append({
                'case_id': case['case_id'],
                'group': case['group'],
                'status': detail.run.status,
                'routed_knowledge': routed_knowledge,
                'alignment_applied': bool(ctx_info.get('alignment_applied')),
                'aligned_queries': ctx_info.get('aligned_queries') or [],
                'retrieved_files': retrieved_files,
                'file_hit': file_hit,
                'verified': bool(state.get('verified')),
                'term_hit_ratio': (len(term_hits) / len(expected_terms)) if expected_terms else 1.0,
                'llm_calls': detail.run.metrics.llm_call_count,
                'total_tokens': detail.run.metrics.total_tokens,
                'duration_ms': detail.run.metrics.duration_ms,
            })
        return results
    finally:
        cc.POLICY_VERSION = original_policy
        cc.PROMPT_VERSION = original_prompt
        cc.INSTRUCTIONS = original_instructions
        cc.system_scope = original_scope


def _summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    group_a = [r for r in rows if r['group'] == 'A_macro_alignment']
    positive = [r for r in rows if r['group'] != 'C_missing_boundary']
    return {
        'total': len(rows),
        'group_a_knowledge_route_rate': round(sum(r['routed_knowledge'] for r in group_a) / max(1, len(group_a)), 3),
        'group_a_file_hit_rate': round(sum(r['file_hit'] for r in group_a) / max(1, len(group_a)), 3),
        'positive_verified_rate': round(sum(r['verified'] for r in positive) / max(1, len(positive)), 3),
        'avg_term_hit_ratio': round(sum(r['term_hit_ratio'] for r in positive) / max(1, len(positive)), 3),
        'avg_tokens': round(sum(r['total_tokens'] for r in rows) / max(1, len(rows)), 1),
        'avg_duration_ms': round(sum(r['duration_ms'] for r in rows) / max(1, len(rows)), 1),
    }


def main() -> int:
    load_dotenv(PROJECT_ROOT / '.env')
    parser = argparse.ArgumentParser(description='前后对比评测：知识库画像与需求翻译对齐')
    parser.add_argument('--cases', default=str(PROJECT_ROOT / 'data' / 'fashion-demo' / 'eval_alignment_cases.json'))
    parser.add_argument('--source-id', default=None, help='已有本地知识源 ID（不传则临时导入 data/fashion-demo/materials）')
    parser.add_argument('--version', type=int, default=None, help='知识源版本号')
    parser.add_argument('--workflow-id', default='multi_hop_qa_fixed', choices=['multi_hop_qa_fixed', 'multi_hop_qa_v0'])
    parser.add_argument('--retrieval-mode', default='bm25', choices=['bm25', 'embedding', 'hybrid'])
    parser.add_argument('--output', default=None, help='可选导出 JSON 报告路径')
    parser.add_argument('--profile-only', action='store_true', help='离线仅输出知识源画像检查，不发起模型调用')
    args = parser.parse_args()

    cases = json.loads(Path(args.cases).read_text(encoding='utf-8'))
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        knowledge_dir = Path(os.environ['MAQA_KNOWLEDGE_DIR']).resolve() if args.source_id and os.environ.get('MAQA_KNOWLEDGE_DIR') else (tmp_path / 'knowledge')
        if args.source_id and not os.environ.get('MAQA_KNOWLEDGE_DIR'):
            knowledge_dir = PROJECT_ROOT / 'data' / 'knowledge'
        os.environ['MAQA_KNOWLEDGE_DIR'] = str(knowledge_dir)
        store = KnowledgeStore(knowledge_dir)
        source_id, version = _prepare_source(store, args.source_id, args.version)
        snapshot = store.resolve('local', source_id, version)
        snapshot['source_type'] = 'document_corpus'
        profile = compact_profile_for_prompt(load_or_build_profile(snapshot))

        if args.profile_only:
            print(json.dumps({'source_id': source_id, 'version': version, 'profile': profile}, ensure_ascii=False, indent=2))
            return 0

        if os.getenv('MAQA_DISABLE_MODEL_CALLS') == '1':
            print('MAQA_DISABLE_MODEL_CALLS=1 已禁用模型调用；如需仅检查离线画像请加 --profile-only。')
            return 2

        baseline = _run_mode('baseline_v4', cases, source_id=source_id, source_version=version,
                             workflow_id=args.workflow_id, retrieval_mode=args.retrieval_mode,
                             knowledge_dir=knowledge_dir, work_dir=tmp_path)
        aligned = _run_mode('aligned_v5', cases, source_id=source_id, source_version=version,
                            workflow_id=args.workflow_id, retrieval_mode=args.retrieval_mode,
                            knowledge_dir=knowledge_dir, work_dir=tmp_path)
        report = {
            'source_id': source_id,
            'version': version,
            'workflow_id': args.workflow_id,
            'retrieval_mode': args.retrieval_mode,
            'profile_dimensions': (profile or {}).get('dimensions', []),
            'summary': {'baseline_v4': _summarize(baseline), 'aligned_v5': _summarize(aligned)},
            'cases': {'baseline_v4': baseline, 'aligned_v5': aligned},
        }
        if args.output:
            Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report['summary'], ensure_ascii=False, indent=2))
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
