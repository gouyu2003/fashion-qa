"""Server-to-server API. Browser management routes retain Session + CSRF."""
import asyncio
import json
import sqlite3
import time
from typing import Annotated, Literal
from uuid import uuid4

from anyio import to_thread
from fastapi import APIRouter, Query, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from backend.auth_api import current_user
from backend.member_views import pick
from src.runtime.chat_stream import answer_events
from src.runtime.published import PublishedError
from src.runtime.repository import RepositoryError
from src.runtime.specs import StrictSpec


router = APIRouter(prefix='/api/v1', tags=['Published systems'])
# Windows PowerShell 5.1 decodes JSON as Latin-1 without an explicit response charset.
JSON_UTF8 = 'application/json; charset=utf-8'
bearer = HTTPBearer(scheme_name='PublishedKey', auto_error=False)
KEYS = '/systems/{system_id}/versions/{version}/api-keys'
KEY = '/api-keys/{key_id}'
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Status = Literal['running', 'completed', 'failed', 'cancelled', 'interrupted']


class CreateKey(StrictSpec):
    name: Name
    expires_at: AwareDatetime | None = None
    allow_web_search: bool = Field(False, strict=True)


class ChangeKey(StrictSpec):
    name: Name | None = None
    status: Literal['enabled', 'disabled'] | None = None
    allow_web_search: bool | None = Field(None, strict=True)


class PublishedQuestion(StrictSpec):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    user_id: Identifier | None = None
    conversation_id: Identifier | None = None
    request_id: Identifier = Field(default_factory=lambda: uuid4().hex)
    stream: bool = Field(False, strict=True)
    web_search: bool = Field(False, strict=True)

    @model_validator(mode='after')
    def check_owner(self):
        if self.conversation_id and not self.user_id:
            raise ValueError('多轮会话必须提供用户标识。')
        return self


def error_body(exc, request_id):
    error = {'code': exc.code, 'message': str(exc)}
    if exc.retry:
        error['retry_after'] = exc.retry
    return {'request_id': request_id, 'error': error}


def error_response(request, exc):
    headers = {'Cache-Control': 'no-store, no-transform'}
    if exc.retry:
        headers['Retry-After'] = str(exc.retry)
    if exc.status == 401:
        headers['WWW-Authenticate'] = 'Bearer'
    body = (error_body(exc, request.state.published_request_id)
            if hasattr(request.state, 'published_request_id') else {'detail': str(exc)})
    return JSONResponse(body, status_code=exc.status, headers=headers, media_type=JSON_UTF8)


@router.get(KEYS)
def list_keys(system_id: str, version: str, request: Request):
    return {'items': request.app.state.published.keys(system_id, version)}


@router.post(KEYS, status_code=201)
def create_key(system_id: str, version: str, body: CreateKey, request: Request):
    expires = body.expires_at.timestamp() if body.expires_at else None
    if expires is not None and expires <= time.time():
        raise PublishedError(422, 'invalid_expiry', '有效期须晚于当前时间。')
    return request.app.state.published.create(system_id, version, body.name, expires, current_user(request)['id'],
                                              allow_web_search=body.allow_web_search)


@router.patch(KEY)
def change_key(key_id: str, body: ChangeKey, request: Request):
    if not body.name and not body.status and body.allow_web_search is None:
        raise PublishedError(422, 'empty_change', '请选择需要修改的名称、状态或联网权限。')
    return request.app.state.published.change(key_id, body.name, body.status, body.allow_web_search)


@router.delete(KEY)
def revoke_key(key_id: str, request: Request):
    return request.app.state.published.change(key_id, status='revoked')


@router.get(KEY + '/calls')
def calls(key_id: str, request: Request, status: Status | None = None, start: float | None = None,
          end: float | None = None, page: int = Query(1, ge=1, le=1000000), size: int = Query(20, ge=1, le=100)):
    return request.app.state.published.calls(key_id, status, start, end, page, size)


@router.get(KEY + '/stats')
def stats(key_id: str, request: Request):
    return request.app.state.published.calls(key_id, size=0)['stats']


def result_view(state):
    sources = []
    for evidence in state.get('supporting_evidence') or []:
        item = pick(evidence, 'evidence_id', 'text', 'filename', 'source_title', 'source_version',
                    'source_paragraph', 'heading_path', 'line_start', 'line_end', 'char_start', 'char_end',
                    'location_kind', 'record_id', 'sheet_name', 'row_number', 'page_number')
        sources.append(item)
    status = (state.get('chat_context') or {}).get('web_search_status', 'disabled')
    web_sources = [pick(item, 'web_id', 'title', 'url', 'snippet', 'source', 'published_at')
                   for item in state.get('web_evidence') or []] if status in ('completed', 'summary_failed') else []
    return {'answer': state.get('answer', ''), 'verified': state.get('verified'),
            'web_sources': web_sources, 'web_search_status': status,
            'verification_applicable': state.get('verification_applicable'), 'sources': sources}


def poll(service, key, run_id, cursor, reconcile):
    if reconcile:
        service.interactive.reconcile(run_id)
    with service.repository._connection() as db:
        row = db.execute('SELECT status,error_type,final_state_json FROM runs WHERE run_id=?', (run_id,)).fetchone()
    # Read the terminal state first, then drain all committed chunks before completed.
    events = answer_events(service.repository, run_id, cursor) if cursor is not None else []
    service.check(key)
    if row['status'] == 'running':
        return events, None
    if row['status'] != 'completed':
        if row['error_type'] == 'timeout':
            raise PublishedError(504, 'timeout', '本轮问答超时。')
        raise PublishedError(503, 'run_' + row['status'], '本轮问答未完成，请联系管理员。')
    return events, result_view(json.loads(row['final_state_json'] or '{}'))


def frame(name, data):
    return 'event: ' + name + '\ndata: ' + json.dumps(data, ensure_ascii=False) + '\n\n'


async def responses(service, key, receipt, streaming):
    run_id = receipt['run_id']
    meta = {**pick(receipt, 'conversation_id', 'request_id'), **pick(key, 'system_id', 'system_version')}
    cursor = -1 if streaming else None
    next_check, heartbeat = 0, time.monotonic() + 10
    if streaming:
        yield frame('started', meta)
    try:
        while True:
            now = time.monotonic()
            reconcile = now >= next_check
            if reconcile:
                next_check = now + 1
            events, result = await to_thread.run_sync(poll, service, key, run_id, cursor, reconcile)
            for index, event in enumerate(events):
                if index:
                    # A slow client replaying a large batch can lose access between frames.
                    await to_thread.run_sync(service.check, key)
                cursor = event['answer_sequence']
                yield frame(event['type'], {'sequence': cursor, **pick(event['payload'], 'part', 'text')})
            if result is not None:
                if events:
                    await to_thread.run_sync(service.check, key)
                data = {**meta, **result}
                yield frame('completed', data) if streaming else data
                return
            if streaming and now >= heartbeat:
                yield ': keep-alive\n\n'
                heartbeat = now + 10
            await asyncio.sleep(.08 if streaming else .25)
    except (sqlite3.Error, RepositoryError, PublishedError) as exc:
        error = exc if isinstance(exc, PublishedError) else PublishedError(503, 'service_unavailable', '问答服务暂不可用。', 5)
        if not streaming:
            raise error
        yield frame('error', error_body(error, receipt['request_id']))


@router.post('/published/{system_id}/chat', responses={
    200: {'description': '问答结果或流式回答', 'content': {'text/event-stream': {}}},
    401: {'description': '密钥无效'}, 403: {'description': '密钥无权调用此系统'},
    409: {'description': '请求编号冲突或发布版本不可用'}, 429: {'description': '密钥调用过于频繁'},
    503: {'description': '忙碌或运行失败'}, 504: {'description': '执行超时'},
})
async def published_chat(system_id: str, body: PublishedQuestion, request: Request,
                         credential: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)]):
    service = request.app.state.published
    request.state.published_request_id = body.request_id
    try:
        token = credential.credentials if credential and len(request.headers.getlist('authorization')) == 1 else ''
        key = await to_thread.run_sync(service.authenticate, token, system_id)
        receipt = await to_thread.run_sync(service.submit, key, body.question, body.user_id or '',
                                           body.conversation_id, body.request_id, body.web_search)
    except (sqlite3.Error, RepositoryError) as exc:
        raise PublishedError(503, 'service_unavailable', '问答服务暂不可用。', 5) from exc
    output = responses(service, key, receipt, body.stream)
    if body.stream:
        return StreamingResponse(output, media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})
    return JSONResponse(await anext(output), media_type=JSON_UTF8)
