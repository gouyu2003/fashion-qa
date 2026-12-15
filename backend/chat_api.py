"""Persistent conversations; execution delegates to the existing Run service."""
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, model_validator

from src.runtime.specs import StrictSpec
from backend.auth_api import current_user, is_admin
from backend.member_views import activity_view, conversation_view, message_view, pick

router = APIRouter(prefix='/api/v1/conversations', tags=['conversations'])


def chat_store(request):
    return request.app.state.chat.for_owner(current_user(request)['id'])


def present(request, document):
    return document if is_admin(request) else conversation_view(document)


class CreateConversation(StrictSpec):
    client_request_id: str = Field(min_length=1, max_length=100)
    system_id: str = Field(min_length=1)
    system_version: str | None = Field(default=None, pattern=r'^v[1-9][0-9]*$')
    draft_revision: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode='after')
    def version_selection(self):
        if (self.system_version is None) == (self.draft_revision is None):
            raise ValueError('请选择一个发布版本或已保存草稿修订。')
        return self


class SendMessage(StrictSpec):
    client_request_id: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=2000)
    web_search: bool = False

    @model_validator(mode='after')
    def nonempty(self):
        self.question = self.question.strip()
        if not self.question:
            raise ValueError('问题不能为空。')
        return self


class RenameConversation(StrictSpec):
    title: str = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def nonempty(self):
        self.title = self.title.strip()
        if not self.title:
            raise ValueError('标题不能为空。')
        return self


@router.post('', status_code=201)
def create(body: CreateConversation, request: Request):
    if not is_admin(request) and body.draft_revision is not None:
        raise HTTPException(403, '企划成员只能使用已发布系统。')
    return present(request, chat_store(request).create(body.model_dump(exclude={'client_request_id'}), body.client_request_id))


@router.get('')
def conversations(request: Request):
    return {'items': [present(request, document) for document in chat_store(request).list()]}


@router.get('/{conversation_id}')
def conversation(conversation_id: str, request: Request):
    return present(request, chat_store(request).get(conversation_id))


@router.patch('/{conversation_id}')
def rename(conversation_id: str, body: RenameConversation, request: Request):
    return present(request, chat_store(request).rename(conversation_id, body.title))


@router.delete('/{conversation_id}', status_code=204)
def delete(conversation_id: str, request: Request):
    chat_store(request).delete(conversation_id)
    return Response(status_code=204)


@router.get('/{conversation_id}/messages')
def messages(conversation_id: str, request: Request):
    store = chat_store(request)
    store.get(conversation_id)
    items = store.messages(conversation_id)
    return {'items': items if is_admin(request) else [message_view(item) for item in items]}


@router.post('/{conversation_id}/messages', status_code=202)
def send(conversation_id: str, body: SendMessage, request: Request):
    admin = is_admin(request)
    submitted = chat_store(request).send(
        conversation_id, body.question, body.client_request_id,
        published_only=not admin, web_search=body.web_search,
    )
    return submitted if admin else {**activity_view(submitted),
        **pick(submitted, 'conversation_id', 'user_message_id', 'assistant_message_id')}
