"""Deterministic and optional semantic capability profiles for document corpora."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from functools import lru_cache
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.knowledge.corpus import document_topic_title, load_corpus
from src.paths import resolve_runtime_path

PROFILE_VERSION = 'profile-v1'
MAX_DIMENSIONS = 20
MAX_VOCAB_HINTS = 24
MAX_DOC_TOPICS = 30
MAX_DOC_FIELDS = 6
MAX_EXCERPT_CHARS = 140
DEFAULT_PROMPT_CHAR_BUDGET = 3200

_BOLD_FIELD_RE = re.compile(
    r'^(?:[-*+]\s*)?\*\*([^\*\n]{1,24}?)\*\*[:：\s]+(.+?)\s*$'
)
_COLON_FIELD_RE = re.compile(
    r'^(?:[-*+]\s*)?([A-Za-z0-9\u4e00-\u9fff（）()/_-]{1,18})[:：]\s*(.+?)\s*$'
)
_URL_RE = re.compile(r'https?://\S+')
_MD_LINK_RE = re.compile(r'\[([^\]]+)\]\([^\)]+\)')
_IGNORED_FIELDS = frozenset({
    '数据性质', '原文链接', '发布方', '发布日期', '原文定位', '详情链接', '发布时间',
    'note', 'url', 'link', 'source',
})
_HIGH_SIGNAL_FIELDS = (
    '面料名称', '名称', '卡号', '货号', '成分', '颜色', '关键色', '克重', '门幅',
    '面料分类', '工艺', '厚薄', '密度与织法', '供应类型',
    '手感与透感', '手感', '透感', '风格摘要', '配色摘要', '适用季节', '洗护条件', '洗护',
)


class TranslationHint(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    user_intent: str = Field(min_length=1, max_length=120)
    target_dimensions: list[str] = Field(min_length=1, max_length=6)
    sample_terms: list[str] = Field(default_factory=list, max_length=8)


class SemanticProfileOutput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    capability_summary: str = Field(min_length=1, max_length=600)
    translation_hints: list[TranslationHint] = Field(default_factory=list, max_length=8)


def _clean_text(value: str, limit: int = 80) -> str:
    text = _MD_LINK_RE.sub(r'\1', value or '')
    text = _URL_RE.sub('', text)
    text = re.sub(r'\*\*|\*|__|`|#', '', text)
    text = ' '.join(text.split())
    if len(text) > limit:
        return text[: max(1, limit - 1)].rstrip() + '…'
    return text


def _extract_fields_from_text(text: str) -> list[tuple[str, str]]:
    extracted: list[tuple[str, str]] = []
    for raw_line in (text or '').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        match = _BOLD_FIELD_RE.match(line) or _COLON_FIELD_RE.match(line)
        if not match:
            continue
        key = _clean_text(match.group(1), 24).strip('：: ')
        value = _clean_text(match.group(2), 80)
        if not key or not value or key.casefold() in _IGNORED_FIELDS:
            continue
        if len(key) <= 1 or key.isdigit():
            continue
        extracted.append((key, value))
    return extracted


def _normalize_doc_chunks(corpus: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    by_doc: dict[str, list[dict[str, Any]]] = {}
    for chunk in corpus.get('chunks', []):
        filename = chunk.get('filename') or chunk.get('source_title') or ''
        by_doc.setdefault(filename, []).append(chunk)
    return by_doc


def build_deterministic_profile(
    corpus: dict[str, Any],
    *,
    name: str = '',
    max_docs: int = MAX_DOC_TOPICS,
) -> dict[str, Any]:
    """Extract structured attribute dimensions, headings, and compact doc summaries offline."""
    documents = corpus.get('documents') or []
    chunks_by_doc = _normalize_doc_chunks(corpus)
    dimension_counts: Counter[str] = Counter()
    high_signal_counts: Counter[str] = Counter()
    vocab_hints: list[str] = []
    vocab_seen: set[str] = set()
    topics: list[dict[str, Any]] = []

    def add_vocab(term: str) -> None:
        cleaned = _clean_text(term, 40)
        if not cleaned or len(cleaned) < 2 or cleaned in vocab_seen:
            return
        vocab_seen.add(cleaned)
        if len(vocab_hints) < MAX_VOCAB_HINTS:
            vocab_hints.append(cleaned)

    for doc in documents:
        filename = doc.get('filename') or ''
        doc_chunks = chunks_by_doc.get(filename, [])
        if not doc_chunks:
            continue
        title = document_topic_title(filename)
        if title:
            add_vocab(title)
        headings: list[str] = []
        fields: dict[str, str] = {}
        body_snippets: list[str] = []
        row_chunks = 0

        for chunk in doc_chunks:
            if chunk.get('location_kind') == 'row':
                row_chunks += 1
            for heading in chunk.get('heading_path') or []:
                cleaned_h = _clean_text(str(heading), 48)
                if cleaned_h and cleaned_h not in headings and len(headings) < 4:
                    headings.append(cleaned_h)
                    if not re.fullmatch(r'第\s*\d+\s*[行条]|表格\s*\d+|第\s*\d+\s*页|JSON|CSV', cleaned_h):
                        add_vocab(cleaned_h)
            text = chunk.get('text') or ''
            for key, value in _extract_fields_from_text(text):
                dimension_counts[key] += 1
                if key not in fields and len(fields) < MAX_DOC_FIELDS:
                    fields[key] = value
                if key in _HIGH_SIGNAL_FIELDS and len(value) <= 32:
                    cleaned_val = _clean_text(value, 40)
                    if cleaned_val and len(cleaned_val) >= 2:
                        high_signal_counts[cleaned_val] += 1
            if not body_snippets and text.strip():
                snippet = _clean_text(text, MAX_EXCERPT_CHARS)
                if snippet:
                    body_snippets.append(snippet)

        if fields:
            excerpt_parts = [f'{k}: {v}' for k, v in list(fields.items())[:4]]
            excerpt = _clean_text('；'.join(excerpt_parts), MAX_EXCERPT_CHARS)
        else:
            excerpt = body_snippets[0] if body_snippets else ''
        if row_chunks > 1 and excerpt:
            excerpt = _clean_text(f'共 {row_chunks} 条记录；示例：{excerpt}', MAX_EXCERPT_CHARS)

        if len(topics) < max_docs:
            topics.append({
                'filename': filename,
                'title': title or filename,
                'headings': headings,
                'fields': fields,
                'excerpt': excerpt,
            })

    for term, _ in high_signal_counts.most_common():
        if len(vocab_hints) >= MAX_VOCAB_HINTS:
            break
        add_vocab(term)

    dimensions = [key for key, _ in dimension_counts.most_common(MAX_DIMENSIONS)]
    return {
        'profile_version': PROFILE_VERSION,
        'source_name': name,
        'document_count': len(documents),
        'chunk_count': len(corpus.get('chunks') or []),
        'capability_summary': '',
        'translation_hints': [],
        'dimensions': dimensions,
        'vocabulary_hints': vocab_hints,
        'topics': topics,
    }


def compact_profile_for_prompt(
    profile: dict[str, Any] | None,
    *,
    max_chars: int = DEFAULT_PROMPT_CHAR_BUDGET,
) -> dict[str, Any] | None:
    """Return a prompt-safe bounded copy of a knowledge profile."""
    if not isinstance(profile, dict):
        return None
    compact = {
        'profile_version': profile.get('profile_version', PROFILE_VERSION),
        'document_count': int(profile.get('document_count', 0)),
        'dimensions': list(profile.get('dimensions') or [])[:MAX_DIMENSIONS],
        'vocabulary_hints': list(profile.get('vocabulary_hints') or [])[:MAX_VOCAB_HINTS],
        'topics': [
            {
                'title': item.get('title', ''),
                **({'fields': dict(list((item.get('fields') or {}).items())[:4])} if item.get('fields') else {}),
                **({'excerpt': item['excerpt']} if item.get('excerpt') else {}),
            }
            for item in (profile.get('topics') or [])[:MAX_DOC_TOPICS]
        ],
    }
    if profile.get('capability_summary'):
        compact['capability_summary'] = str(profile['capability_summary'])[:600]
    if profile.get('translation_hints'):
        compact['translation_hints'] = deepcopy(list(profile['translation_hints'])[:6])

    serialized = json.dumps(compact, ensure_ascii=False)
    if len(serialized) <= max_chars:
        return compact

    # Trim per-topic detail first, then topic count, keeping dimensions & summary intact.
    for item in compact['topics']:
        item.pop('fields', None)
        if item.get('excerpt'):
            item['excerpt'] = item['excerpt'][:60]
    while len(json.dumps(compact, ensure_ascii=False)) > max_chars and len(compact['topics']) > 5:
        compact['topics'].pop()
    while len(json.dumps(compact, ensure_ascii=False)) > max_chars and compact['vocabulary_hints']:
        compact['vocabulary_hints'].pop()
    return compact


@lru_cache(maxsize=16)
def _cached_profile_from_corpus(resolved_path: str, sha256: str, name: str) -> dict[str, Any] | None:
    path = Path(resolved_path)
    if not path.is_file():
        return None
    try:
        corpus = load_corpus(path)
    except (OSError, ValueError):
        return None
    if not isinstance(corpus.get('documents'), list) or not isinstance(corpus.get('chunks'), list):
        return None
    return build_deterministic_profile(corpus, name=name)


def load_or_build_profile(source: dict[str, Any] | None) -> dict[str, Any] | None:
    """Use persisted profile when present; lazily derive one for legacy corpus snapshots."""
    if not isinstance(source, dict):
        return None
    if isinstance(source.get('profile'), dict):
        return source['profile']
    source_type = source.get('source_type')
    if source_type and source_type != 'document_corpus':
        return None
    resolved_path = source.get('resolved_path')
    if not isinstance(resolved_path, str) or not resolved_path:
        return None
    normalized = str(resolve_runtime_path(resolved_path, kind='knowledge'))
    return _cached_profile_from_corpus(normalized, str(source.get('sha256') or ''), str(source.get('name') or ''))


def synthesize_semantic_profile(
    profile: dict[str, Any],
    model_config: dict[str, Any],
    *,
    usage_collector: Any = None,
    llm: Any = None,
) -> dict[str, Any]:
    """Optionally enrich a deterministic profile with an LLM capability summary."""
    import os
    from src.agents.structured_output import invoke_json
    from src.llm import build_chat_model

    if llm is None and os.getenv('MAQA_DISABLE_MODEL_CALLS') == '1':
        raise RuntimeError('当前环境已禁用外部模型调用（MAQA_DISABLE_MODEL_CALLS=1）。')

    compact = compact_profile_for_prompt(profile, max_chars=4000) or {}
    prompt = (
        '你是知识库画像整理助手。请根据给定的文档目录、字段维度与摘要，'
        '用简洁中文总结该知识库的能力边界与常见“用户宏观表达 -> 知识库属性维度”的对齐提示。\n'
        '只输出一个 JSON 对象，格式：'
        '{"capability_summary":"1到2句说明该知识库覆盖的内容、字段粒度和适用问题",'
        '"translation_hints":[{"user_intent":"用户宏观/口语化需求","target_dimensions":["知识库字段1"],"sample_terms":["检索词1"]}]}\n'
        '输入画像数据：\n' + json.dumps(compact, ensure_ascii=False)
    )
    chat = llm if llm is not None else build_chat_model({'model_config': model_config})
    data, _diagnostics = invoke_json(
        chat, prompt, 1, usage_collector,
        validate=SemanticProfileOutput.model_validate,
        max_tokens=min(int(model_config.get('max_tokens', 1024)), 1024),
    )
    if data is None:
        raise ValueError('知识库语义摘要生成失败，请检查模型配置后重试。')
    validated = SemanticProfileOutput.model_validate(data)
    return {
        **deepcopy(profile),
        'capability_summary': validated.capability_summary,
        'translation_hints': [item.model_dump() for item in validated.translation_hints],
    }
