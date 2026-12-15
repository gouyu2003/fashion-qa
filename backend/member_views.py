"""Allowlisted representations for the planning workspace."""
from datetime import datetime

from pydantic import BaseModel
from src.knowledge.corpus import EXTRA_LOCATION_FIELDS

from src.runtime.chat_context import ROUTING_RETRY_MESSAGE
from src.runtime.models import RunStatus


def pick(value, *fields):
    return {field: value[field] for field in fields if field in value}


def source_summaries(snapshot):
    sources = snapshot.get('sources') or {'source': snapshot.get('source') or {}}
    result = []
    for source in sources.values():
        if source and source.get('name'):
            summary = pick(source, 'name', 'version')
            if summary not in result:
                result.append(summary)
    return result


def conversation_view(document):
    result = pick(document, 'conversation_id', 'title', 'created_at', 'updated_at', 'preview', 'active_run_id')
    result['system_ref'] = pick(document['system_ref'], 'system_id', 'name', 'kind', 'system_version')
    if 'config_snapshot' in document:
        result['sources'] = source_summaries(document['config_snapshot'])
    return result


def answer_view(state):
    result = pick(state, 'answer', 'verified', 'verification_applicable', 'failure_type')
    if state.get('response_parts'):
        result['response_parts'] = [pick(part, 'kind', 'content') for part in state['response_parts']]
    if state.get('supporting_evidence'):
        result['supporting_evidence'] = [
            pick(item, 'sq_id', 'text', 'source_title', 'source_id', 'source_version', 'source_paragraph',
                 'evidence_id', 'document_id', 'chunk_id', 'filename', 'heading_path',
                 'line_start', 'line_end', 'char_start', 'char_end', *EXTRA_LOCATION_FIELDS)
            for item in state['supporting_evidence']
        ]
    if state.get('web_evidence'):
        result['web_evidence'] = [
            pick(item, 'web_id', 'title', 'url', 'snippet', 'source', 'published_at', 'query')
            for item in state['web_evidence']
        ]
    return result


def message_view(message):
    result = pick(message, 'message_id', 'conversation_id', 'role', 'content', 'turn_index',
                  'sequence', 'run_id', 'status', 'created_at', 'finished_at')
    error = message.get('error') or None
    if error and error != ROUTING_RETRY_MESSAGE:
        error = '本轮回答未完成。'
    result.update(context=pick(message['context'], 'intent'), result=answer_view(message['result']), error=error)
    return result


def activity_view(activity):
    return pick(activity, 'run_id', 'status', 'cancel_requested', 'events_url')


class MemberRunSummary(BaseModel):
    run_id: str
    question: str
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    system_ref: dict
    result: dict


def run_view(run):
    return MemberRunSummary(
        run_id=run.context.run_id, question=run.context.question, status=run.status,
        started_at=run.started_at, finished_at=run.finished_at, duration_ms=run.metrics.duration_ms,
        system_ref=pick(run.context.config_snapshot.get('system_ref', {}), 'name', 'system_version'),
        result=answer_view(run.final_state or {}),
    )
