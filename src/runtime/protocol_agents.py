"""Structured public collaboration messages, with evidence checked separately."""
import json
from typing import Literal
from pydantic import Field, model_validator
from src.runtime.specs import StrictSpec
from src.agents import answer_validator
from src.agents.structured_output import SchemaViolation, invoke_json


class Assignment(StrictSpec):
    task_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    agent_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_-]{0,63}$')
    instruction: str = Field(min_length=1, max_length=2000)


class LeadDecision(StrictSpec):
    action: Literal['dispatch', 'review']
    tasks: list[Assignment] = Field(default_factory=list, max_length=3)
    summary: str = Field(default='', max_length=6000)
    reason: str = Field(min_length=1, max_length=2000)

    @model_validator(mode='after')
    def valid_tasks(self):
        if (self.action == 'dispatch') != bool(self.tasks):
            raise SchemaViolation('action_tasks_mismatch', 'dispatch 必须包含任务，review 不得包含任务。', 'tasks')
        if len({t.task_id for t in self.tasks}) != len(self.tasks):
            raise SchemaViolation('duplicate_task_id', '本轮任务 ID 不能重复。', 'tasks')
        if any(not t.instruction.strip() for t in self.tasks):
            raise SchemaViolation('blank_instruction', '任务内容不能为空。', 'tasks')
        if self.action == 'review' and not self.summary.strip():
            raise SchemaViolation('missing_summary', '提交审核时需给出汇总答案。', 'summary')
        return self


def lead_decision(config, input_data, usage):
    candidates = {c['agent_id'] for c in input_data['candidates']}
    completed = any(c['kind'] == 'dispatch' for c in input_data['reads'])
    schema = LeadDecision.model_json_schema()
    schema['$defs']['Assignment']['properties']['agent_id']['enum'] = sorted(candidates)
    examples = {}
    if candidates:
        examples['dispatch'] = {'action': 'dispatch', 'tasks': [{
            'task_id': 'lookup_1', 'agent_id': input_data['candidates'][0]['agent_id'],
            'instruction': 'Find the specific fact assigned to this expert in its bound materials.'}],
            'summary': '', 'reason': 'This expert covers the required fact.'}
    if completed:
        examples['review'] = {'action': 'review', 'tasks': [],
            'summary': 'Summarize only facts actually supported by completed_results; state any missing facts.',
            'reason': 'The available expert results are ready for review.'}
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps({
        'stage': 'lead', 'question': input_data['question'], 'instructions': input_data['task']['instruction'],
        'candidates': input_data['candidates'], 'completed_results': input_data['reads'],
        'output_contract': schema, 'format_examples': examples,
        'allowed_actions': ['dispatch', 'review'] if completed else ['dispatch'],
        'rules': 'Return exactly one JSON object matching output_contract, with no Markdown or extra fields. '
                 'action must be exactly dispatch or review, never the phrase "dispatch or review". '
                 'On the first turn you MUST dispatch; review is allowed only after completed expert results exist. '
                 'Dispatch 1 to 3 concrete tasks only to relevant registered candidates. Copy agent_id exactly, not the name. '
                 'Use unique task_id values matching ^[A-Za-z][A-Za-z0-9_-]{0,63}$. Instructions must not be blank. '
                 'The examples demonstrate format only: select experts and write tasks for the actual question. '
                 'Never claim evidence not supplied. After inspecting results, dispatch missing work or review with '
                 'tasks=[] and a nonblank concise summary. Always provide a nonempty reason.'}, ensure_ascii=False)
    def validate(data):
        decision = LeadDecision.model_validate(data)
        for index, task in enumerate(decision.tasks):
            if task.agent_id not in candidates:
                raise SchemaViolation('unregistered_agent', '目标专家未注册，请原样复制 candidates 中的 agent_id。', f'tasks.{index}.agent_id')
        if decision.action == 'review' and not completed:
            raise SchemaViolation('review_before_dispatch', '至少完成一轮专家任务后才能汇总；本轮必须 dispatch。', 'action')
    result, diagnostics = invoke_json(answer_validator.default_llm(config), prompt,
        config.get('failure_handling', {}).get('max_retries', 2), usage, validate=validate,
        max_tokens=config['model_config']['max_tokens'])
    if result is None:
        from src.runtime.protocol_runtime import ProtocolExecutionError
        issues = diagnostics['calls'][-1].get('validation_errors', [])
        detail = '；'.join(f"{e['path']}: {e['message']}" for e in issues[:3])
        raise ProtocolExecutionError('Lead 未返回合法的分派决定。' + (f'最后一次校验：{detail}' if detail else ''))
    return {**LeadDecision.model_validate(result).model_dump(), 'model_diagnostics': diagnostics}


class Challenge(StrictSpec):
    target_call_id: str = Field(min_length=1, max_length=100)
    stance: Literal['agree', 'challenge', 'missing']
    issue: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=30)


class Critique(StrictSpec):
    critiques: list[Challenge] = Field(min_length=1, max_length=3)
    summary: str = Field(min_length=1, max_length=3000)


class Response(StrictSpec):
    critique_call_id: str = Field(min_length=1, max_length=100)
    accepted: bool
    response: str = Field(min_length=1, max_length=2000)


class Reference(StrictSpec):
    sq_id: str = Field(min_length=1, max_length=100)
    evidence_id: str = Field(min_length=1, max_length=100)


class Revision(StrictSpec):
    answer: str = Field(max_length=8000)
    verified: bool
    failure_type: Literal['none', 'insufficient', 'conflict']
    supporting_evidence: list[Reference] = Field(default_factory=list, max_length=50)
    verification_note: str = Field(min_length=1, max_length=3000)
    responses: list[Response] = Field(default_factory=list, max_length=6)
    change_note: str = Field(min_length=1, max_length=3000)


def current_opinions(reads):
    result = {}
    for call in reads:
        if call['kind'] not in ('propose', 'revise'): continue
        old = result.get(call['agent_id'])
        if old is None or (call['kind'] == 'revise' and (old['kind'] != 'revise' or call['round'] >= old['round'])):
            result[call['agent_id']] = call
    return result


def debate_message(stage, agent_id, config, input_data, local, usage):
    opinions = current_opinions(input_data['reads'])
    peer_ids = input_data.get('peer_ids', [])
    targets = {opinions[key]['call_id'] for key in peer_ids if key in opinions}
    mine = {c['call_id'] for c in input_data['reads'] if c['agent_id'] == agent_id and c['kind'] in ('propose', 'revise')}
    incoming = {c['call_id'] for c in input_data['reads'] if c['kind'] == 'critique'
                and any(ch['target_call_id'] in mine for ch in c['output'].get('critiques', []))}
    known = {(g['sq_id'], c['evidence_id']) for g in local['evidence_chunks'] for c in g['chunks']}
    evidence_ids = {e for _, e in known}
    contract = Critique if stage.kind == 'critique' else Revision
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps({
        'stage': stage.kind, 'agent_id': agent_id, 'question': input_data['question'],
        'instructions': stage.instructions, 'previous_public_messages': input_data['reads'],
        'target_call_ids': sorted(targets), 'incoming_critique_call_ids': sorted(incoming),
        'evidence': local['evidence_chunks'], 'output_schema': contract.model_json_schema(),
        'rules': 'Return only the specified JSON. Opinions are not facts. Agree honestly when evidence agrees; do not invent disagreement. '
                 'Critique every target_call_id once using supplied evidence_ids, or flag missing evidence. '
                 'For revision respond to each incoming_critique_call_id once, explain accepted/rejected changes, '
                 'preserve unsupported uncertainties, and cite only exact supplied sq_id/evidence_id pairs.'}, ensure_ascii=False)
    def validate(data):
        msg = contract.model_validate(data)
        if stage.kind == 'critique':
            ids = [c.target_call_id for c in msg.critiques]
            if not targets or set(ids) != targets or len(set(ids)) != len(ids):
                raise SchemaViolation('critique_targets_mismatch', '质疑目标必须完整且唯一地对应当前同伴观点。', 'critiques.target_call_id')
            if any(not set(c.evidence_ids) <= evidence_ids for c in msg.critiques):
                raise SchemaViolation('critique_unknown_evidence', '质疑引用了未提供的证据，请复制现有证据标识。', 'critiques.evidence_ids')
        else:
            ids = [r.critique_call_id for r in msg.responses]
            if set(ids) != incoming or len(ids) != len(set(ids)):
                raise SchemaViolation('revision_responses_mismatch', '修订必须回应每条针对本人的质疑，不能遗漏或重复。', 'responses.critique_call_id')
            if msg.answer.strip() and not msg.supporting_evidence:
                raise SchemaViolation('revision_missing_citation', '修订答案必须附可追溯引用。', 'supporting_evidence')
            if any((r.sq_id, r.evidence_id) not in known for r in msg.supporting_evidence):
                raise SchemaViolation('revision_unknown_citation', '修订引用无法定位，请复制已提供的子问题和证据标识。', 'supporting_evidence')
    result, diagnostics = invoke_json(answer_validator.default_llm(config), prompt,
        config.get('failure_handling', {}).get('max_retries', 2), usage, validate=validate,
        max_tokens=config['model_config']['max_tokens'])
    if result is None:
        from src.runtime.protocol_runtime import ProtocolExecutionError
        raise ProtocolExecutionError('专家未返回合法的质疑或修订消息。')
    result = contract.model_validate(result).model_dump()
    if stage.kind == 'revise':
        parsed = answer_validator.parse_verification(json.dumps(result), local, require_citations=True)
        result.update(parsed)
    return {**result, 'model_diagnostics': diagnostics, 'evidence_chunks': local['evidence_chunks']}


class ReActAction(StrictSpec):
    """Structured Thought/Action output for a single bounded ReAct iteration."""

    thought: str = Field(min_length=1, max_length=2000)
    action: Literal['local_search', 'web_search', 'finish']
    query: str = Field(default='', max_length=500)
    keywords: list[str] = Field(default_factory=list, max_length=6)
    summary: str = Field(default='', max_length=4000)

    @model_validator(mode='after')
    def check_action_fields(self):
        if self.action in ('local_search', 'web_search') and not self.query.strip():
            raise SchemaViolation('missing_query', '检索动作必须提供非空 query。', 'query')
        if self.action == 'finish' and not self.summary.strip():
            raise SchemaViolation('missing_summary', '结束动作必须提供 summary 说明。', 'summary')
        return self


def _react_prior_state(reads: list[dict]) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """Reconstruct cumulative ReAct history, sub-questions, local evidence, and web evidence."""
    for call in reversed(reads):
        if call.get('kind') == 'react' and isinstance(call.get('output'), dict):
            out = call['output']
            return (
                list(out.get('react_history') or []),
                list(out.get('sub_questions') or []),
                list(out.get('evidence_chunks') or []),
                list(out.get('web_evidence') or []),
            )
    return [], [], [], []


def _merge_local_groups(existing: list[dict], new_group: dict) -> tuple[list[dict], int]:
    seen_ids = {c.get('evidence_id') for g in existing for c in g.get('chunks', []) if c.get('evidence_id')}
    fresh = [c for c in new_group.get('chunks', []) if c.get('evidence_id') not in seen_ids]
    if not fresh:
        return existing, 0
    return [*existing, {**new_group, 'chunks': fresh}], len(fresh)


def _merge_web_results(existing: list[dict], results: list[dict]) -> tuple[list[dict], list[dict]]:
    seen_urls = {str(item.get('url') or '').strip() for item in existing if item.get('url')}
    merged = list(existing)
    added = []
    for item in results:
        url = str(item.get('url') or '').strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        entry = {**item, 'web_id': f'W{len(merged) + 1}'}
        merged.append(entry)
        added.append(entry)
    return merged, added


def _execute_react_tool(
    decision: ReActAction,
    *,
    round_no: int,
    config: dict,
    retriever,
    allow_web_search: bool,
    local_groups: list[dict],
    sub_questions: list[dict],
    web_items: list[dict],
    history: list[dict],
) -> tuple[str, list[dict], list[dict], list[dict], list[dict], bool, str | None]:
    """Execute one ReAct tool action cleanly with duplicate-query and permission guards."""
    query = decision.query.strip()
    norm_key = (decision.action, ' '.join(query.casefold().split()))
    seen_keys = {
        (item.get('action'), ' '.join(str(item.get('query') or '').casefold().split()))
        for item in history
        if item.get('action') in ('local_search', 'web_search')
    }
    if decision.action == 'finish':
        return '准备汇总已有证据并进入最终审核。', local_groups, [], sub_questions, web_items, True, None
    if norm_key in seen_keys:
        repeat_count = sum(1 for item in history if item.get('duplicate_skipped'))
        obs = f'跳过重复检索：此前已查过相同 {decision.action} 条件「{query}」。请换用不同关键词、改换工具或选择 finish。'
        return obs, local_groups, [], sub_questions, web_items, repeat_count >= 1, None
    if decision.action == 'local_search':
        from src.agents.retriever import retriever_fn
        from src.runtime.nodes import evidence_ids

        sq = {'id': f'sq_react_{round_no}', 'question': query, 'keywords': list(decision.keywords), 'depends_on': []}
        retrieved = retriever_fn({'question': query, 'sub_questions': [sq]}, retriever=retriever, agent_config=config)
        stamped = evidence_ids(retrieved['evidence_chunks'])
        new_group = stamped[0] if stamped else {'sq_id': sq['id'], 'chunks': [], 'sufficiency': 'unknown'}
        merged_local, added_count = _merge_local_groups(local_groups, new_group)
        next_sqs = [*sub_questions, sq]
        total_hits = len(new_group.get('chunks', []))
        if added_count == 0:
            obs = f'本地检索「{query}」命中 {total_hits} 条，无新增不重复片段（可能与前序轮次重复或未覆盖）。'
        else:
            previews = '；'.join(f"{c.get('filename') or c.get('doc_id') or c.get('source_title') or ''}: {c.get('text', '')[:140]}" for c in merged_local[-1]['chunks'][:3])
            obs = f'本地检索「{query}」新增 {added_count} 条证据（总命中 {total_hits} 条）：{previews}'
        return obs, merged_local, ([merged_local[-1]] if added_count else []), next_sqs, web_items, False, None

    if not allow_web_search:
        obs = '联网搜索未开启（当前会话仅允许 local_search 或 finish），未发起外部网络请求。'
        return obs, local_groups, [], sub_questions, web_items, False, None

    from src.knowledge.web_search import WebSearchError, search_web
    try:
        payload = search_web(query)
        merged_web, added = _merge_web_results(web_items, payload.get('results') or [])
        if not added:
            obs = f'联网搜索「{query}」未获取到新的可用外部网页结果。'
        else:
            previews = '；'.join(f"[{r['web_id']}] {r.get('title', '')}: {r.get('snippet', '')[:120]}" for r in added[:4])
            obs = f'联网搜索「{query}」新增 {len(added)} 条外部来源：{previews}'
        return obs, local_groups, [], sub_questions, merged_web, False, 'found' if added else 'no_results'
    except WebSearchError:
        # Observations may enter later model prompts. Keep provider diagnostics out of them.
        return '联网搜索暂不可用，未能获取实时信息。', local_groups, [], sub_questions, web_items, False, 'unavailable'


def react_step(stage, agent_id, config, source, input_data, usage, *, retriever, allow_web_search: bool = False):
    """Execute one bounded Thought/Action/Observation ReAct turn."""
    history, sub_questions, local_groups, web_items = _react_prior_state(input_data['reads'])
    round_no = len(history) + 1
    max_steps = getattr(stage, 'max_visits', 5) or 5
    remaining = max(0, max_steps - round_no)
    allowed_actions = ['local_search', 'web_search', 'finish'] if allow_web_search else ['local_search', 'finish']
    evidence_brief = [
        {'sq_id': g.get('sq_id'), 'docs': [c.get('doc_id') for c in g.get('chunks', [])], 'chunk_count': len(g.get('chunks', []))}
        for g in local_groups
    ]
    web_brief = [{'web_id': w.get('web_id'), 'title': w.get('title'), 'snippet': str(w.get('snippet') or '')[:160]} for w in web_items]
    prompt = config['model_config']['system_prompt'] + '\n' + json.dumps({
        'stage': 'react',
        'round': round_no,
        'max_steps': max_steps,
        'remaining_steps_after_this': remaining,
        'question': input_data['question'],
        'instructions': getattr(stage, 'instructions', ''),
        'allowed_actions': allowed_actions,
        'web_search_enabled': allow_web_search,
        'react_history': history,
        'collected_local_evidence_summary': evidence_brief,
        'collected_web_evidence_summary': web_brief,
        'output_schema': ReActAction.model_json_schema(),
        'rules': (
            'Return exactly one JSON object matching output_schema with no Markdown or extra text. '
            'Use short, focused, single-topic queries when searching; avoid repeating identical queries. '
            'For complex multi-part questions, split local product/standard lookups (local_search) '
            'from external trend/certification lookups (web_search, only if allowed_actions includes web_search). '
            'If remaining_steps_after_this == 0 or sufficient evidence (or clear boundary) is gathered, prefer action="finish" with a concise summary.'
        ),
    }, ensure_ascii=False)
    result, diagnostics = invoke_json(
        answer_validator.default_llm(config),
        prompt,
        config.get('failure_handling', {}).get('max_retries', 2),
        usage,
        validate=lambda data: ReActAction.model_validate(data),
        max_tokens=config['model_config']['max_tokens'],
    )
    if result is None:
        from src.runtime.protocol_runtime import ProtocolExecutionError
        raise ProtocolExecutionError('ReAct 智能体未返回合法的推理动作。')
    decision = ReActAction.model_validate(result)
    obs, merged_local, newly_retrieved, next_sqs, merged_web, should_finish, web_outcome = _execute_react_tool(
        decision, round_no=round_no, config=config, retriever=retriever, allow_web_search=allow_web_search,
        local_groups=local_groups, sub_questions=sub_questions, web_items=web_items, history=history,
    )
    duplicate_skipped = obs.startswith('跳过重复检索：')
    step_record = {
        'round': round_no,
        'thought': decision.thought,
        'action': decision.action,
        'query': decision.query.strip(),
        'keywords': list(decision.keywords),
        'observation': obs,
        **({'duplicate_skipped': True} if duplicate_skipped else {}),
    }
    return {
        'thought': decision.thought,
        'action': 'react_finish' if should_finish else 'react_continue',
        'react_action': decision.action,
        **({'web_search_outcome': web_outcome} if web_outcome else {}),
        'query': decision.query.strip(),
        'keywords': list(decision.keywords),
        'summary': decision.summary,
        'observation': obs,
        'sub_questions': next_sqs,
        'evidence_chunks': merged_local,
        'retrieved_evidence_chunks': newly_retrieved,
        'web_evidence': merged_web,
        'react_history': [*history, step_record],
        'model_diagnostics': diagnostics,
    }
