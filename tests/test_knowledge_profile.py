"""Offline tests for knowledge corpus capability profiles and legacy fallback."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from fixture_http import AdminClient as TestClient

from backend.app import app
from src.knowledge.corpus import prepare_corpus
from src.knowledge.profile import (
    build_deterministic_profile,
    compact_profile_for_prompt,
    load_or_build_profile,
    synthesize_semantic_profile,
)
from src.knowledge.store import KnowledgeStore
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository

FASHION_MATERIALS_DIR = Path(__file__).resolve().parents[1] / 'data' / 'fashion-demo' / 'materials'


def test_deterministic_profile_extracts_fashion_dimensions_and_topics():
    files = [(p.name, p.read_bytes()) for p in sorted(FASHION_MATERIALS_DIR.glob('*.md'))]
    corpus, _ = prepare_corpus(files)
    profile = build_deterministic_profile(corpus, name='服装面料演示库')

    assert profile['profile_version'] == 'profile-v1'
    assert profile['document_count'] == len(files)
    for dim in ('成分', '颜色', '克重', '洗护条件'):
        assert dim in profile['dimensions']
    titles = {item['title'] for item in profile['topics']}
    assert '模拟面料卡-FAB-001' in titles
    assert '上海面辅料展2027春夏趋势' in titles
    assert any('棉混纺府绸' in item['excerpt'] for item in profile['topics'])


def test_store_persists_profile_and_lazily_recovers_legacy_versions(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_KNOWLEDGE_DIR', str(tmp_path / 'knowledge'))
    store = KnowledgeStore()
    files = [(p.name, p.read_bytes()) for p in sorted(FASHION_MATERIALS_DIR.glob('*.md'))[:3]]
    imported = store.import_files('local', '面料卡', files, report_version=True)
    source_id, version = imported['source_id'], imported['import_version']

    resolved = store.resolve('local', source_id, version)
    assert resolved['profile']['document_count'] == 3
    assert '成分' in resolved['profile']['dimensions']

    # Simulate an older version imported before profile persistence existed.
    legacy = {k: v for k, v in resolved.items() if k != 'profile'}
    legacy['source_type'] = 'document_corpus'
    recovered = load_or_build_profile(legacy)
    assert recovered is not None
    assert recovered['document_count'] == 3
    assert '成分' in recovered['dimensions']


def test_compact_profile_respects_character_budget_without_leaking_paths():
    topics = [
        {
            'filename': f'{i:02d}-面料卡.md',
            'title': f'面料卡-{i}',
            'headings': ['规格'],
            'fields': {'成分': '100% 棉', '颜色': '乳白色', '克重': '125 g/m²', '手感': '柔软'},
            'excerpt': '很长的摘要文本' * 15,
        }
        for i in range(25)
    ]
    raw = {
        'profile_version': 'profile-v1',
        'document_count': 25,
        'capability_summary': '面料选择与趋势知识库',
        'dimensions': ['成分', '颜色', '克重', '手感'],
        'vocabulary_hints': ['乳白色', '棉混纺'],
        'topics': topics,
    }
    compact = compact_profile_for_prompt(raw, max_chars=1200)
    assert compact is not None
    assert len(json.dumps(compact, ensure_ascii=False)) <= 1200
    assert compact['dimensions'] == ['成分', '颜色', '克重', '手感']
    assert compact['capability_summary'] == '面料选择与趋势知识库'


def test_synthesize_semantic_profile_and_api_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('MAQA_KNOWLEDGE_DIR', str(tmp_path / 'knowledge'))
    monkeypatch.setenv('MAQA_SYSTEMS_DIR', str(tmp_path / 'systems'))
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '1')

    class StubLLM:
        def invoke(self, prompt):
            assert 'dimensions' in prompt
            return SimpleNamespace(
                content=json.dumps({
                    'capability_summary': '覆盖 2027 春夏面料趋势与 FAB 系列面料规格卡，支持按风格、成分、克重与洗护筛选。',
                    'translation_hints': [
                        {
                            'user_intent': '体现少女感',
                            'target_dimensions': ['手感', '透感', '颜色'],
                            'sample_terms': ['轻薄', '柔软', '乳白色'],
                        }
                    ],
                }),
                usage_metadata={'input_tokens': 12, 'output_tokens': 8, 'total_tokens': 20},
            )

    files = [(p.name, p.read_bytes()) for p in sorted(FASHION_MATERIALS_DIR.glob('*.md'))[:2]]
    store = KnowledgeStore()
    imported = store.import_files('local', '面料演示', files, report_version=True)
    base_profile = load_or_build_profile(store.resolve('local', imported['source_id'], 1))
    enriched = synthesize_semantic_profile(base_profile, {'model_name': 'stub', 'max_tokens': 1024}, llm=StubLLM())
    assert '面料规格卡' in enriched['capability_summary']
    assert enriched['translation_hints'][0]['user_intent'] == '体现少女感'

    monkeypatch.setattr('src.llm.build_chat_model', lambda cfg: StubLLM())
    original_factory = app.state.run_service_factory
    app.state.run_service_factory = lambda: RunService(SQLiteRunRepository(tmp_path / 'runs.sqlite3'))
    try:
        with TestClient(app) as client:
            monkeypatch.delenv('MAQA_DISABLE_MODEL_CALLS', raising=False)
            resp = client.post(f"/api/v1/knowledge/sources/{imported['source_id']}/versions/1/profile")
            assert resp.status_code == 200
            body = resp.json()
            assert body['profile']['capability_summary'].startswith('覆盖 2027')
    finally:
        app.state.run_service_factory = original_factory


def test_deterministic_profile_handles_multirow_json_and_skips_linked_image_topics(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image

    img_stream = BytesIO()
    Image.new('RGB', (120, 120), '#767952').save(img_stream, 'JPEG')
    raw_json = json.dumps([
        {
            '卡号': 'M1PC01',
            '面料名称': '印花植绒',
            '成分': '100%锦纶',
            '面料分类': '面料-梭织类-染色类',
            '工艺': '染色',
            '详情链接': 'https://example.com/1',
            '发布时间': '2026-04-16',
        },
        {
            '卡号': 'M1PC02',
            '面料名称': '亚麻棉色织条',
            '成分': '45%棉 55%亚麻',
            '面料分类': '面料-梭织类-色织类',
            '工艺': '色织',
            '详情链接': 'https://example.com/2',
            '发布时间': '2026-04-16',
        },
    ], ensure_ascii=False).encode('utf-8')
    corpus, _ = prepare_corpus([
        ('fabtank.json', raw_json),
        ('M1PC01_印花植绒.jpg', img_stream.getvalue()),
    ])
    profile = build_deterministic_profile(corpus, name='公开面料库')
    assert profile['document_count'] == 2
    assert len(profile['topics']) == 1
    assert profile['topics'][0]['filename'] == 'fabtank.json'
    assert '共 2 条记录' in profile['topics'][0]['excerpt']
    assert '详情链接' not in profile['dimensions']
    assert '发布时间' not in profile['dimensions']
    assert '面料分类' in profile['dimensions']
    assert '100%锦纶' in profile['vocabulary_hints']
