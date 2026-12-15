"""Chat-only generation and deterministic assembly; evidence verdicts stay intact."""
import json

from pydantic import BaseModel, ConfigDict, Field

from src.agents.structured_output import invoke_json
from src.runtime.chat_messages import to_llm_messages


class GeneralResponseError(ValueError):
    pass


class WebResponseError(ValueError):
    pass


WEB_INSTRUCTIONS = '''你是问答平台的联网补充助手。请严格根据提供的联网搜索结果（web_results）回答问题，可使用 Markdown。
只陈述 web_results 中有明确依据的外部信息，并在对应语句末尾用 [W1]、[W2] 形式标注来源编号（编号须与输入中的 web_id 一致）。
不要把联网搜索结果冒充为本地绑定知识库已核验的事实，不要编造未在 web_results 中出现的网址、指标或产品规格。
如果提供了本轮知识库结果，请作为上下文参考，仅补充本地缺失或需外部时效性验证的部分。
若联网结果仍不足以确认某些细节，请明确说明边界。只输出 JSON：{"answer":"非空的联网补充正文"}。
不要输出思维过程。'''


class GeneralResponse(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    answer: str = Field(min_length=1)


def general_response(chat, question, knowledge, collector):
    from src.llm import build_chat_model
    config = chat['config']
    prompt = config['general_instructions'] + '\n输入数据：\n' + json.dumps({
        'system': config['system_scope'], 'messages': to_llm_messages(chat['history']),
        'general_question': question, 'knowledge_result': knowledge,
    }, ensure_ascii=False)
    usage = collector.for_agent('chat_general')
    data, diagnostics = invoke_json(build_chat_model({'model_config': config['general_model_config']}),
        prompt, 1, usage, validate=GeneralResponse.model_validate,
        max_tokens=config['general_model_config']['max_tokens'], answer_part='general')
    usage.check_cancelled()
    if data is None:
        raise GeneralResponseError('通用回答生成失败，请重新发送。已保存的知识库结果可在运行详情中查看。')
    return GeneralResponse.model_validate(data).answer, diagnostics


def knowledge_part(state):
    answer = (state.get('answer') or '').strip()
    if state.get('verified') is True and answer:
        return {'kind': 'knowledge', 'content': answer}
    if state.get('failure_type') == 'output_error':
        raise GeneralResponseError('知识库回答输出无效，请重新发送或查看运行详情。')
    if state.get('failure_type') == 'conflict' or state.get('conflict_flag'):
        content = '当前知识源中的相关资料存在冲突，暂时无法确认答案。请补充权威资料或进一步明确问题。'
    else:
        chat_ctx = state.get('chat_context') or {}
        note = str(chat_ctx.get('alignment_note') or '').strip()
        if chat_ctx.get('alignment_applied') and note:
            content = (f'已结合知识库维度进行需求翻译（{note}），但根据当前绑定的知识源，'
                       '仍没有找到足以回答该问题的依据。请补充相关资料或进一步明确筛选条件。')
        else:
            content = '根据当前绑定的知识源，没有找到足以回答该问题的依据。请补充相关资料或进一步明确问题。'
    return {'kind': 'knowledge', 'content': content}


def web_response(chat, question, web_results, knowledge, collector):
    from src.llm import build_chat_model
    config = chat['config']
    model_config = {**config['general_model_config'], 'temperature': 0.2, 'system_prompt': WEB_INSTRUCTIONS}
    prompt = WEB_INSTRUCTIONS + '\n输入数据：\n' + json.dumps({
        'system': config['system_scope'],
        'messages': to_llm_messages(chat['history']),
        'question': question,
        'knowledge_result': knowledge,
        'web_results': web_results,
    }, ensure_ascii=False)
    usage = collector.for_agent('chat_web')
    data, diagnostics = invoke_json(build_chat_model({'model_config': model_config}),
        prompt, 1, usage, validate=GeneralResponse.model_validate,
        max_tokens=model_config['max_tokens'], answer_part='web')
    usage.check_cancelled()
    if data is None:
        raise WebResponseError('联网补充回答生成失败，请稍后重试。')
    return GeneralResponse.model_validate(data).answer, diagnostics


def assemble_parts(parts):
    if len(parts) == 1:
        return parts[0]['content']
    titles = {'knowledge': '知识库部分', 'web': '联网补充', 'general': '通用部分'}
    return '\n\n'.join(f"### {titles[part['kind']]}\n\n{part['content']}" for part in parts)
