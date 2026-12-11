import json

import httpx
import pytest
from langchain_core.messages import AIMessageChunk

from src.agents.streaming_output import AnswerDecoder
from src.agents.structured_output import InvalidCitation, invoke_json
from src.llm_usage import LLMUsageCollector


class RecordingStream:
    def __init__(self):
        self.events = []

    def reset(self, part):
        self.events.append(('reset', part, ''))

    def delta(self, part, text):
        if text:
            self.events.append(('delta', part, text))

    def flush(self, part):
        pass


class StreamModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.closed = 0

    def stream(self, prompt):
        try:
            for chunk in next(self.responses):
                if isinstance(chunk, Exception):
                    raise chunk
                yield AIMessageChunk(content=chunk)
            yield AIMessageChunk(content='', response_metadata={'finish_reason': 'stop'},
                                 usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})
        finally:
            self.closed += 1

    def invoke(self, prompt):
        pytest.fail('answer must use the streaming provider path')


def collector():
    usage = LLMUsageCollector()
    usage.answer_stream = RecordingStream()
    return usage


@pytest.mark.parametrize('fenced', [False, True])
@pytest.mark.parametrize('escaped', [False, True])
def test_answer_decoder_handles_every_split_and_never_exposes_other_fields(fenced, escaped):
    answer = '纯棉 "机洗"\n温度\\条件 🧵 café'
    raw = json.dumps({'private': {'answer': 'hidden'}, 'notes': 'hidden', 'answer': answer,
                      'reasoning_content': 'hidden'}, ensure_ascii=escaped)
    if fenced:
        raw = '```json\n' + raw + '\n```'
    for split in range(len(raw) + 1):
        decoder = AnswerDecoder()
        assert decoder.feed(raw[:split]) + decoder.feed(raw[split:]) == answer
    decoder = AnswerDecoder()
    assert ''.join(decoder.feed(char) for char in raw) == answer


def test_stream_reaches_client_before_json_is_complete_and_preserves_usage():
    usage = collector()

    class Model(StreamModel):
        def stream(self, prompt):
            yield AIMessageChunk(content='{"answer":"第一段')
            assert usage.answer_stream.events[-1] == ('delta', 'knowledge', '第一段')
            yield AIMessageChunk(content='，第二段。"}', response_metadata={'finish_reason': 'stop'},
                                 usage_metadata={'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15})

    data, diagnostics = invoke_json(Model([]), 'prompt', 0, usage,
                                    validate=lambda data: None, answer_part='knowledge')
    assert data['answer'] == '第一段，第二段。'
    assert diagnostics['output_error'] is None
    assert usage.snapshot().call_count == 1
    assert usage.snapshot().total_tokens == 15


def test_schema_repair_withdraws_old_answer_and_counts_both_calls():
    usage = collector()
    model = StreamModel([['{"answer":"错误草稿"}'], ['{"answer":"正确正文"}']])

    def validate(data):
        if data['answer'] == '错误草稿':
            raise InvalidCitation()

    data, diagnostics = invoke_json(model, 'prompt', 1, usage, validate=validate, answer_part='knowledge')
    events = usage.answer_stream.events
    wrong = events.index(('delta', 'knowledge', '错误草稿'))
    right = events.index(('delta', 'knowledge', '正确正文'))
    assert ('reset', 'knowledge', '') in events[wrong + 1:right]
    assert data['answer'] == '正确正文' and diagnostics['retry_count'] == 1
    assert usage.snapshot().call_count == 2 and usage.snapshot().total_tokens == 30
    assert model.closed == 2


def test_transport_retry_resets_partial_text_and_keeps_unknown_usage(monkeypatch):
    from src.model_errors import REQUEST_RETRY_POLICY
    monkeypatch.setitem(REQUEST_RETRY_POLICY, 'backoff_seconds', 0)
    usage = collector()
    model = StreamModel([['{"answer":"未完成', httpx.ReadTimeout('offline')], ['{"answer":"重试完成"}']])
    data, _ = invoke_json(model, 'prompt', 0, usage, validate=lambda data: None, answer_part='general')
    assert data['answer'] == '重试完成'
    assert usage.snapshot().call_count == 2 and usage.snapshot().total_tokens is None
    assert model.closed == 2
    assert usage.answer_stream.events.count(('reset', 'general', '')) >= 2


def test_truncated_or_invalid_output_is_withdrawn():
    for raw in ('{"answer":"草稿', '{"answer":"草稿","invalid":}'):
        usage = collector()
        data, _ = invoke_json(StreamModel([[raw]]), 'prompt', 0, usage,
                              validate=lambda data: None, answer_part='general')
        assert data is None
        assert usage.answer_stream.events[-1] == ('reset', 'general', '')


def test_non_chat_calls_keep_invoke_and_no_stream_events():
    usage = LLMUsageCollector()

    class Model:
        def invoke(self, prompt):
            return AIMessageChunk(content='{"answer":"完整结果"}')

        def stream(self, prompt):
            pytest.fail('batch/non-chat must not stream')

    data, _ = invoke_json(Model(), 'prompt', 0, usage, validate=lambda data: None, answer_part='knowledge')
    assert data['answer'] == '完整结果'


@pytest.mark.parametrize('finish_reason', ['stop', 'length'])
def test_real_openai_adapter_streams_with_usage_from_offline_http(monkeypatch, finish_reason):
    from src.llm import build_chat_model
    base = 'http://127.0.0.1:19999/v1'
    monkeypatch.setenv('MAQA_OFFLINE_HTTP_STUB', base)
    monkeypatch.setenv('DEEPSEEK_BASE_URL', base)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-test-key')
    seen = []

    def request(req):
        seen.append(json.loads(req.content))
        chunks = []
        for text, finish in [('{"answer":"棉', None), ('面料"}', None), ('', finish_reason)]:
            value = {'id': 'offline', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                     'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': text}, 'finish_reason': finish}]}
            if finish:
                value['usage'] = {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}
            chunks.append('data: ' + json.dumps(value, ensure_ascii=False) + '\n\n')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              content=''.join(chunks) + 'data: [DONE]\n\n')

    model = build_chat_model({'model_config': {'model_name': 'test'}})
    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        # Replace just the SDK HTTP transport; exercise the installed ChatOpenAI streaming adapter.
        import openai
        model.root_client = openai.OpenAI(api_key='offline-test-key', base_url=base, http_client=client, max_retries=0)
        model.client = model.root_client.chat.completions
        usage = collector()
        data, diagnostics = invoke_json(model, 'prompt', 0, usage, validate=lambda data: None, answer_part='general')
    if finish_reason == 'stop':
        assert data['answer'] == '棉面料'
    else:
        assert data is None and diagnostics['output_error'] == 'truncated_response'
        assert usage.answer_stream.events[-1] == ('reset', 'general', '')
    assert seen[0]['stream'] is True and seen[0]['stream_options']['include_usage'] is True
    assert usage.snapshot().total_tokens == 15


def test_rejected_knowledge_preview_is_withdrawn_before_retrieval_retry():
    from src.agents.answer_validator import answer_validator_fn
    usage = collector()
    raw = json.dumps({'answer': '证据不足的草稿', 'verified': False, 'failure_type': 'insufficient',
                      'supporting_evidence': []}, ensure_ascii=False)
    result = answer_validator_fn({'question': '成分？', 'sub_questions': [], 'evidence_chunks': []},
                                 llm=StreamModel([[raw]]), usage_collector=usage)
    assert result['verified'] is False
    assert ('delta', 'knowledge', '证据不足的草稿') in usage.answer_stream.events
    assert usage.answer_stream.events[-1] == ('reset', 'knowledge', '')


def test_internal_expert_output_is_not_published_to_the_chat():
    from src.agents.answer_validator import answer_validator_fn
    usage = collector()

    class Model:
        def invoke(self, prompt):
            return AIMessageChunk(content=json.dumps({'answer': '内部专家候选', 'verified': False,
                'failure_type': 'insufficient', 'supporting_evidence': []}))

        def stream(self, prompt):
            pytest.fail('internal expert must not publish a chat preview')

    answer_validator_fn({'question': '成分？', 'sub_questions': [], 'evidence_chunks': []},
                        llm=Model(), usage_collector=usage, expert_mode=True)
    assert usage.answer_stream.events == []
