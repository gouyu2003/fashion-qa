"""HTTP session policy and account endpoints."""
import hmac
import re
from typing import Annotated, Literal
from uuid import uuid4

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from backend.auth_store import AuthError, SESSION_SECONDS, is_allowed_local_client
from src.runtime.specs import StrictSpec

COOKIE = 'maqa_session'
CSRF_HEADER = 'X-CSRF-Token'
PUBLIC = {('GET', '/api/v1/health'), ('POST', '/api/v1/auth/login')}
DOCS = {'/docs', '/docs/oauth2-redirect', '/redoc', '/openapi.json'}
PUBLISHED_CHAT = re.compile(r'/api/v1/published/[^/]+/chat')
MEMBER = {
    ('GET', '/api/v1/auth/me'), ('POST', '/api/v1/auth/logout'), ('PUT', '/api/v1/auth/password'),
    ('GET', '/api/v1/conversations'), ('POST', '/api/v1/conversations'),
    *{(method, '/api/v1/conversations/{conversation_id}') for method in ('GET', 'PATCH', 'DELETE')},
    ('GET', '/api/v1/conversations/{conversation_id}/messages'),
    ('POST', '/api/v1/conversations/{conversation_id}/messages'),
    ('GET', '/api/v1/systems'),
    ('GET', '/api/v1/knowledge/sources'), ('GET', '/api/v1/knowledge/sources/{source_id}'),
    ('GET', '/api/v1/knowledge/sources/{source_id}/versions/{version}/chunks'),
    ('GET', '/api/v1/knowledge/sources/{source_id}/versions/{version}/files/{filename}'),
    ('POST', '/api/v1/knowledge/sources/{source_id}/versions/{version}/search'),
    ('GET', '/api/v1/runs/{run_id}'), ('GET', '/api/v1/runs/{run_id}/status'),
    ('POST', '/api/v1/runs/{run_id}/cancel'), ('GET', '/api/v1/runs/{run_id}/events/stream'),
}

auth_router = APIRouter(prefix='/api/v1/auth')
users_router = APIRouter(prefix='/api/v1/users')


def auth_response(status, detail, retry_after=None):
    headers = {'Cache-Control': 'no-store'}
    if retry_after is not None:
        headers['Retry-After'] = str(retry_after)
    return JSONResponse({'detail': detail}, status_code=status, headers=headers)


def auth_error(_request: Request, exc: AuthError):
    return auth_response(exc.status, str(exc), exc.retry_after)


def session_token(request):
    return request.cookies.get(COOKIE, '')


async def authenticate(request: Request, call_next):
    path = request.scope['path']
    if not (path == '/api/v1' or path.startswith('/api/v1/') or path in DOCS):
        return await call_next(request)
    store = request.app.state.auth
    if not store.settings.enterprise and (
        not request.client
        or not is_allowed_local_client(request.client.host, allow_private=store.settings.allow_private_clients)
        or request.url.hostname not in ('localhost', '127.0.0.1', '::1')
    ):
        return auth_response(403, '本机演示模式只允许回环访问。')
    method = request.method
    if method == 'POST' and PUBLISHED_CHAT.fullmatch(path):
        # Only this exact route uses server credentials. Cookies are never a fallback.
        request.state.published_request_id = uuid4().hex
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store, no-transform'
        return response
    public = (method, path) in PUBLIC
    if not public:
        request.state.session = await to_thread.run_sync(store.session, session_token(request))
        if request.state.session is None:
            return auth_response(401, '请登录后继续。')
        if path in DOCS and not is_admin(request):
            return auth_response(403, '此操作仅限管理员。')
    if method in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        if request.headers.get('origin') not in store.settings.origins:
            return auth_response(403, '请求来源不受信任。')
        if not public:
            token = request.headers.get(CSRF_HEADER, '')
            if not token.isascii() or not hmac.compare_digest(token, request.state.session['csrf_token']):
                return auth_response(403, '会话校验失败，请刷新后重试。')
    response = await call_next(request)
    if response.headers.get('Cache-Control') != 'private, no-store, no-transform':
        response.headers['Cache-Control'] = 'no-store, no-transform'
    return response


def current_user(request):
    return request.state.session['user']


def is_admin(request):
    return current_user(request)['role'] == 'admin'


def enforce_role(request: Request):
    route = request.scope.get('route')
    key = (request.method, getattr(route, 'path', request.url.path))
    if key == ('POST', '/api/v1/published/{system_id}/chat') and hasattr(request.state, 'published_request_id'):
        # The published endpoint verifies its HTTPBearer dependency, never a session.
        return
    if key not in PUBLIC and not is_admin(request) and key not in MEMBER:
        raise HTTPException(403, '此操作仅限管理员。')


def ensure_run_access(request, run_id):
    if not is_admin(request) and not request.app.state.chat.for_owner(current_user(request)['id']).owns_run(run_id):
        raise HTTPException(404, '运行记录不存在。')


def allow_stream(request, run_id):
    if request.app.state.auth.session(session_token(request)) is None:
        return False
    return is_admin(request) or request.app.state.chat.for_owner(current_user(request)['id']).owns_run(run_id)


class Username(StrictSpec):
    username: str = Field(min_length=1, max_length=64, pattern=r'^[a-z0-9_.-]+$')

    @field_validator('username', mode='before')
    @classmethod
    def normalize(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class Login(Username):
    password: str = Field(min_length=1, max_length=128)


NewPassword = Annotated[str, Field(min_length=8, max_length=128)]


class CreateUser(Username):
    password: NewPassword
    role: Literal['admin', 'user'] = 'user'


class UpdateUser(StrictSpec):
    enabled: bool = Field(strict=True)


class ResetPassword(StrictSpec):
    new_password: NewPassword


class ChangePassword(ResetPassword):
    current_password: str = Field(min_length=1, max_length=128)


def clear_cookie(request, response):
    response.delete_cookie(COOKIE, httponly=True, secure=request.app.state.auth.settings.enterprise, samesite='lax')


@auth_router.post('/login')
def login(body: Login, request: Request, response: Response):
    store = request.app.state.auth
    token, session = store.login(body.username, body.password, request.client.host if request.client else '', session_token(request))
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True,
                        secure=store.settings.enterprise, samesite='lax')
    return session


@auth_router.get('/me')
def me(request: Request):
    return request.state.session


@auth_router.post('/logout', status_code=204)
def logout(request: Request, response: Response):
    request.app.state.auth.logout(session_token(request))
    clear_cookie(request, response)


@auth_router.put('/password', status_code=204)
def change_password(body: ChangePassword, request: Request, response: Response):
    request.app.state.auth.set_password(current_user(request)['id'], body.new_password, body.current_password)
    clear_cookie(request, response)


@users_router.get('')
def users(request: Request):
    return {'items': request.app.state.auth.users()}


@users_router.post('', status_code=201)
def create_user(body: CreateUser, request: Request):
    return request.app.state.auth.create_user(body.username, body.role, body.password)


@users_router.patch('/{user_id}')
def update_user(user_id: str, body: UpdateUser, request: Request, response: Response):
    user = request.app.state.auth.set_enabled(user_id, body.enabled)
    if not body.enabled and user_id == current_user(request)['id']:
        clear_cookie(request, response)
    return user


@users_router.put('/{user_id}/password', status_code=204)
def reset_password(user_id: str, body: ResetPassword, request: Request, response: Response):
    request.app.state.auth.set_password(user_id, body.new_password)
    if user_id == current_user(request)['id']:
        clear_cookie(request, response)
