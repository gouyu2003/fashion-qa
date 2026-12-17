"""Multi-Agent QA V0 的 FastAPI 入口。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import os
from pathlib import Path
from uuid import uuid4
from threading import Thread
from typing import Callable

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.schemas import (
    AgentInfo,
    DatasetInfo,
    FlowEdge,
    HealthResponse,
    QuestionRequest,
    BackgroundQuestionRequest,
    RunListResponse,
    SystemInfoResponse,
    SystemOptionsResponse,
    WorkflowOption,
    SourceOption,
)
from src.config_loader import load_json
from backend.auth_api import (
    allow_stream, auth_error, auth_response, auth_router, authenticate, enforce_role,
    ensure_run_access, is_admin, users_router,
)
from backend.auth_store import AuthError, AuthSettings, AuthStore
from backend.member_views import MemberRunSummary, activity_view, run_view
from backend.knowledge_api import router as knowledge_router
from backend.systems_api import router as systems_router
from backend.systems_api import templates_router
from backend.published_api import router as published_router, error_response as published_error
from src.runtime.published import PublishedError, PublishedService
from backend.protocols_api import router as protocols_router
from backend.evaluations_api import router as evaluations_router
from backend.chat_api import router as chat_router
from src.runtime.chat_store import ChatStore
from src.evaluation.platform_store import EvaluationFailure
from src.runtime.system_store import SystemStore, SystemFailure
from src.knowledge.store import KnowledgeStore
from src.knowledge.corpus import ImportFailure
from src.runtime.context import build_v0_run_context
from src.runtime.models import (
    RunContext,
    RunDetail,
    RunEntryPoint,
    RunStatsSummary,
    RunStatus,
    TraceEvent,
)
from src.runtime.service import RunService
from src.runtime.sqlite_repository import SQLiteRunRepository
from src.runtime.system import DEFAULT_CATALOG_PATH, resolve_system
from src.runtime.history import HistoryReader, ExperimentOption, summarize_history
from src.runtime.repository import RepositoryError
from src.runtime.interactive import InteractiveRuns, ExecutionFailure, request_fingerprint
from src.observability import RunObserver, current_observer, diagnostic_codes


RunServiceFactory = Callable[[], RunService]


def build_default_run_service() -> RunService:
    """构造生产环境默认的持久化运行服务。"""

    return RunService(SQLiteRunRepository())


def build_api_run_context(
    question: str, run_id: str | None = None,
    *, workflow_id: str | None = None, source_id: str | None = None, retrieval_mode=None,
    source_version: int | None = None,
    system_id: str | None = None, system_version: str | None = None, draft_revision: int | None = None,
) -> RunContext:
    """根据当前 V0 配置生成一次 API 运行的可复现实验上下文。"""

    return build_v0_run_context(
        question,
        entrypoint="api",
        **({"system_id": system_id, "system_version": system_version, "draft_revision": draft_revision} if system_id else {}),
        run_id=run_id,
        workflow_id=workflow_id,
        retrieval_mode=retrieval_mode,
        source_id=source_id,
        **({"source_version": source_version} if source_version is not None else {}),
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 应用入口负责加载本地环境变量，不输出其中的值。
    load_dotenv()
    app.state.run_service = app.state.run_service_factory()
    service = app.state.run_service
    app.state.auth = AuthStore(service.repository, AuthSettings.from_environment())
    admin_id = app.state.auth.initialize()
    def offline_launcher(manager, context):
        from src.runtime.interactive_worker import execute
        Thread(target=execute, args=(manager.repository, context.run_id, manager.row(context.run_id)['token']),
               kwargs={'service': service, 'hard_exit': lambda _code: None}, daemon=True).start()
    # An injected service factory is the in-process test seam, including patched role models.
    app.state.interactive = InteractiveRuns(service.repository,
        launcher=offline_launcher if getattr(app.state, 'interactive_in_process', False) or app.state.run_service_factory is not build_default_run_service else None)
    app.state.system_store = SystemStore()
    app.state.chat = ChatStore(service.repository, app.state.interactive, app.state.system_store, admin_id)
    app.state.chat.initialize()
    app.state.published = PublishedService(app.state.interactive, app.state.system_store)
    app.state.interactive.reconcile_all()
    app.state.knowledge_store = KnowledgeStore()
    app.state.knowledge_store.recover_interrupted()
    try:
        yield
    finally:
        app.state.knowledge_store.close()
        del app.state.run_service
        del app.state.knowledge_store
        del app.state.system_store
        del app.state.published
        del app.state.auth


app = FastAPI(
    title="Multi-Agent QA V0 API",
    version="0.1.0",
    lifespan=lifespan,
    dependencies=[Depends(enforce_role)],
)
app.state.run_service_factory = build_default_run_service
app.include_router(knowledge_router)
app.include_router(systems_router)
app.include_router(published_router)
app.include_router(templates_router)
app.include_router(protocols_router)
app.include_router(evaluations_router)
app.include_router(chat_router)
app.include_router(auth_router)
app.include_router(users_router)

app.middleware('http')(authenticate)
app.add_exception_handler(AuthError, auth_error)
app.add_exception_handler(PublishedError, published_error)


@app.exception_handler(RequestValidationError)
async def safe_validation(request: Request, exc: RequestValidationError):
    if hasattr(request.state, 'published_request_id'):
        return published_error(request, PublishedError(422, 'invalid_request', '请检查问题、用户标识和会话参数。'))
    if request.url.path.startswith(('/api/v1/auth/', '/api/v1/users')):
        return auth_response(422, '账号信息格式不正确，请核对用户名与密码长度。')
    return await request_validation_exception_handler(request, exc)


def aware_started_from(started_from: datetime | None = None) -> datetime | None:
    if started_from is not None and started_from.utcoffset() is None:
        raise HTTPException(status_code=422, detail="started_from 必须包含时区")
    return started_from


def history_reader(request: Request) -> HistoryReader:
    return HistoryReader(request.app.state.run_service.repository)


@app.exception_handler(SystemFailure)
async def system_failure_handler(_request: Request, exc: SystemFailure):
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


@app.exception_handler(EvaluationFailure)
async def evaluation_failure_handler(_request: Request, exc: EvaluationFailure):
    return JSONResponse(status_code=exc.status, content={"detail": str(exc)})


@app.exception_handler(ExecutionFailure)
async def execution_failure_handler(request: Request, exc: ExecutionFailure):
    if exc.active_run_id and not is_admin(request):
        try:
            ensure_run_access(request, exc.active_run_id)
        except HTTPException:
            return JSONResponse(status_code=exc.status, content={'detail': '当前问答服务忙，请稍后重试。'})
    return JSONResponse(status_code=exc.status, content={"detail": str(exc), "active_run_id": exc.active_run_id})


@app.exception_handler(RepositoryError)
async def history_repository_error(_request: Request, _exc: RepositoryError):
    return JSONResponse(status_code=503, content={"detail": "运行档案读取失败，请检查实验档案是否已完成并可用。"})


@app.get('/api/v1/experiments', response_model=list[ExperimentOption])
def list_experiments(request: Request):
    return history_reader(request).experiments()


@app.get("/api/v1/health", response_model=HealthResponse)
def health() -> HealthResponse:
    system = resolve_system(
        catalog_path=os.getenv("MAQA_SYSTEM_CONFIG_PATH") or DEFAULT_CATALOG_PATH
    )
    return HealthResponse(system_version=system.system_version)


@app.get("/api/v1/system", response_model=SystemInfoResponse)
def system_info() -> SystemInfoResponse:
    system = resolve_system(
        catalog_path=os.getenv("MAQA_SYSTEM_CONFIG_PATH") or DEFAULT_CATALOG_PATH
    )
    agents = {key: agent.config for key, agent in system.agents.items()}
    protocol = system.protocol
    fixture = system.record

    agent_items = [
        AgentInfo(
            agent_id=agent_id,
            name=config["agent_name"],
            role=config["role"],
            description=config.get("description", ""),
        )
        for agent_id, config in agents.items()
    ]
    flow = [
        FlowEdge(
            source=edge["from"],
            target=edge["to"],
            condition=edge.get("condition", edge["route_name"]),
        )
        for edge in protocol["edges"]
    ]
    first_agent = next(iter(agents.values()))

    return SystemInfoResponse(
        name="Multi-Agent QA",
        version=system.system_version,
        protocol_id=protocol["protocol_id"],
        model_name=first_agent["model_config"]["model_name"],
        agents=agent_items,
        flow=flow,
        retry_limits={
            key: int(value)
            for key, value in protocol["routing_rules"]["max_cycles"].items()
        },
        dataset=DatasetInfo(
            name=system.source.name,
            record_id=fixture["_id"],
            question_type=fixture["type"],
            level=fixture.get("level", "unknown"),
            context_count=len(fixture["context"]),
            supporting_fact_count=len(fixture["supporting_facts"]),
            default_question=fixture["question"],
        ),
    )


@app.get("/api/v1/system/options", response_model=SystemOptionsResponse)
def system_options() -> SystemOptionsResponse:
    """Expose only validated, display-safe choices from the active catalog."""
    catalog_path = os.getenv("MAQA_SYSTEM_CONFIG_PATH") or DEFAULT_CATALOG_PATH
    catalog = load_json(catalog_path)
    default_workflow_id = catalog.get("default_workflow_id")
    default_source_id = catalog.get("default_source_id")
    workflows = catalog.get("workflows")
    sources = catalog.get("sources")
    if not isinstance(workflows, dict) or not isinstance(sources, list):
        raise HTTPException(status_code=503, detail="系统配置不可用")
    source_ids = [entry.get("source_id") for entry in sources if isinstance(entry, dict)]
    if (len(source_ids) != len(sources) or not workflows or not sources
            or any(not isinstance(source_id, str) or not source_id for source_id in source_ids)
            or len(set(source_ids)) != len(source_ids)
            or default_workflow_id not in workflows or default_source_id not in source_ids):
        raise HTTPException(status_code=503, detail="系统配置不可用")

    try:
        resolved = {
            (workflow_id, source_id): resolve_system(
                workflow_id, source_id, catalog_path=catalog_path
            )
            for workflow_id in workflows
            for source_id in source_ids
        }
        default = resolved[(default_workflow_id, default_source_id)]
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=503, detail="系统配置不可用") from exc

    workflow_options = []
    for workflow_id in workflows:
        system = resolved[(workflow_id, default_source_id)]
        spec = system.workflow
        workflow_options.append(WorkflowOption(
            workflow_id=workflow_id,
            name=system.protocol.get("protocol_name", workflow_id),
            description=system.protocol.get("description", ""),
            method_id=spec.method_id,
            entry_node=spec.entry_node,
            agents=spec.agents,
            edges=[
                {"source": edge.source, "target": edge.target,
                 "route_name": edge.route_name}
                for edge in spec.edges
            ],
            retry_limits=spec.max_cycles,
        ))

    source_options = []
    for source_id in source_ids:
        system = resolved[(default_workflow_id, source_id)]
        record = system.record
        source_options.append(SourceOption(
            source_id=source_id,
            name=system.source.name,
            source_type=system.source.source_type,
            is_demo=system.source.is_demo,
            record_id=record["_id"],
            question_type=record["type"],
            level=record.get("level", "unknown"),
            context_count=len(record["context"]),
            supporting_fact_count=len(record["supporting_facts"]),
            example_question=record["question"],
        ))
    store = KnowledgeStore()
    for item in store.list_sources(default.system_id):
        if item["current_version"] is None:
            continue
        try:
            store.resolve(default.system_id, item["source_id"])
        except ImportFailure:
            continue
        source_options.append(SourceOption(
            source_id=item["source_id"], name=item["name"], source_type="document_corpus", is_demo=False,
            version=item["current_version"],
            versions=[v["version"] for v in item["versions"] if v["status"] == "ready"],
            file_count=item["file_count"], chunk_count=item["chunk_count"],
            version_details=[{"version": v["version"], "file_count": v["file_count"], "chunk_count": v["chunk_count"]}
                             for v in item["versions"] if v["status"] == "ready"],
        ))
    return SystemOptionsResponse(
        system_id=default.system_id,
        system_version=default.system_version,
        default_workflow_id=default_workflow_id,
        default_source_id=default_source_id,
        workflows=workflow_options,
        sources=source_options,
    )


@app.post("/api/v1/qa/stream")
def stream_question(body: QuestionRequest, request: Request) -> StreamingResponse:
    submitted = submit_question(BackgroundQuestionRequest(**body.model_dump()), request)
    run_id = submitted['run_id']
    return StreamingResponse(request.app.state.interactive.subscribe(run_id, legacy=True, can_stream=lambda: allow_stream(request, run_id)),
        media_type='text/event-stream', headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})


@app.post('/api/v1/qa/runs', status_code=202)
def submit_question(body: BackgroundQuestionRequest, request: Request):
    manager = request.app.state.interactive
    excluded = {'client_request_id'} | ({'retrieval_mode'} if body.retrieval_mode is None else set())
    fingerprint = request_fingerprint(body.model_dump(exclude=excluded))
    key = body.client_request_id or uuid4().hex
    if key.startswith(('chat:', 'published:')):
        raise HTTPException(422, '提交编号无效。')
    existing = manager.existing(key, fingerprint)
    if existing:
        return existing
    run_id = uuid4().hex
    observer = RunObserver(run_id, manager.repository.db_path)
    token = current_observer.set(observer)
    try:
        with observer.span('configuration_load'):
            context = build_api_run_context(
                body.question, run_id=run_id, workflow_id=body.workflow_id, source_id=body.source_id,
                **({'retrieval_mode': body.retrieval_mode} if body.retrieval_mode is not None else {}),
                **({'system_id': body.system_id, 'system_version': body.system_version, 'draft_revision': body.draft_revision} if body.system_id else {}),
                **({'source_version': body.source_version} if body.source_version is not None else {}))
    except SystemFailure as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        current_observer.reset(token)
    return manager.submit(context, key, fingerprint)


@app.get('/api/v1/runs/{run_id}/status')
def execution_status(run_id: str, request: Request):
    ensure_run_access(request, run_id)
    status = request.app.state.interactive.status(run_id)
    return status if is_admin(request) else activity_view(status)


@app.post('/api/v1/runs/{run_id}/cancel')
def cancel_run(run_id: str, request: Request):
    ensure_run_access(request, run_id)
    status = request.app.state.interactive.cancel(run_id)
    return status if is_admin(request) else activity_view(status)


@app.get('/api/v1/runs/{run_id}/events/stream')
def subscribe_run(run_id: str, request: Request, after_sequence: int = Query(-1, ge=-1),
                  after_answer_sequence: int | None = Query(None, ge=-1)):
    ensure_run_access(request, run_id)
    request.app.state.interactive.row(run_id)
    return StreamingResponse(request.app.state.interactive.subscribe(
        run_id, after_sequence, can_stream=lambda: allow_stream(request, run_id), public=not is_admin(request),
        answer_after=after_answer_sequence),
        media_type='text/event-stream', headers={'Cache-Control': 'no-cache, no-transform', 'X-Accel-Buffering': 'no'})


@app.get("/api/v1/runs", response_model=RunListResponse)
def list_runs(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status: RunStatus | None = None,
    diagnostic: str | None = None,
    entrypoint: RunEntryPoint | None = None,
    method_id: str | None = Query(default=None, min_length=1),
    started_from: datetime | None = Depends(aware_started_from),
    experiment_id: str | None = Query(default=None, min_length=1),
    system_id: str | None = Query(default=None, min_length=1),
) -> RunListResponse:
    request.app.state.interactive.reconcile_all()
    reader = history_reader(request)
    filters = {
        "status": status,
        "entrypoint": entrypoint,
        "method_id": method_id,
        "started_from": started_from,
        "experiment_id": experiment_id,
        "system_id": system_id,
    }
    records = reader.records(**filters)
    if diagnostic:
        records = [r for r in records if diagnostic in diagnostic_codes(r.metrics.agent_usage) or r.error and r.error.error_type == diagnostic]
    return RunListResponse(
        items=records[offset:offset + limit],
        total=len(records),
        limit=limit,
        offset=offset,
    )


@app.get("/api/v1/runs/{run_id}", response_model=RunDetail | MemberRunSummary)
def get_run_detail(run_id: str, request: Request,
                   experiment_id: str | None = Query(default=None, min_length=1)) -> RunDetail | MemberRunSummary:
    if not is_admin(request):
        if experiment_id is not None:
            raise HTTPException(403, '实验档案仅供管理员访问。')
        ensure_run_access(request, run_id)
        request.app.state.interactive.reconcile(run_id)
        run = request.app.state.run_service.repository.get_run(run_id)
        return run_view(run)
    request.app.state.interactive.reconcile_all()
    detail = history_reader(request).detail(run_id, experiment_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return detail


@app.get("/api/v1/runs/{run_id}/events", response_model=list[TraceEvent])
def get_run_events(run_id: str, request: Request,
                   experiment_id: str | None = Query(default=None, min_length=1)) -> list[TraceEvent]:
    request.app.state.interactive.reconcile_all()
    detail = history_reader(request).detail(run_id, experiment_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return detail.events


@app.get("/api/v1/stats/summary", response_model=RunStatsSummary)
def get_stats_summary(
    request: Request,
    status: RunStatus | None = None,
    diagnostic: str | None = None,
    entrypoint: RunEntryPoint | None = None,
    method_id: str | None = Query(default=None, min_length=1),
    started_from: datetime | None = Depends(aware_started_from),
    experiment_id: str | None = Query(default=None, min_length=1),
    system_id: str | None = Query(default=None, min_length=1),
) -> RunStatsSummary:
    records = history_reader(request).records(
        status=status, entrypoint=entrypoint, method_id=method_id,
        started_from=started_from,
        experiment_id=experiment_id, system_id=system_id,
    )
    if diagnostic:
        records = [r for r in records if diagnostic in diagnostic_codes(r.metrics.agent_usage) or r.error and r.error.error_type == diagnostic]
    return summarize_history(records)


@app.get(
    "/api/v1/exports/runs.jsonl",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "按筛选条件导出的 UTF-8 JSONL 文件",
            "content": {"application/x-ndjson": {"schema": {"type": "string"}}},
        }
    },
)
def export_runs_jsonl(
    request: Request,
    status: RunStatus | None = None,
    diagnostic: str | None = None,
    entrypoint: RunEntryPoint | None = None,
    method_id: str | None = Query(default=None, min_length=1),
    started_from: datetime | None = Depends(aware_started_from),
    experiment_id: str | None = Query(default=None, min_length=1),
    system_id: str | None = Query(default=None, min_length=1),
) -> StreamingResponse:
    lines = history_reader(request).export(
        status=status, entrypoint=entrypoint, method_id=method_id,
        started_from=started_from,
        experiment_id=experiment_id, system_id=system_id,
    )
    if diagnostic:
        lines = iter([line for line in lines if diagnostic in diagnostic_codes(RunDetail.model_validate_json(line).run.metrics.agent_usage)
                      or (RunDetail.model_validate_json(line).run.error and RunDetail.model_validate_json(line).run.error.error_type == diagnostic)])
    return StreamingResponse(
        lines,
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="runs.jsonl"'},
    )


class SPAStaticFiles(StaticFiles):
    """托管已构建的前端静态资源，并将非 API/非资源路径回退到 index.html。"""

    async def get_response(self, path: str, scope):
        normalized = path.replace("\\", "/").lstrip("/")
        if normalized == "api" or normalized.startswith("api/") or normalized in ("docs", "redoc", "openapi.json"):
            raise StarletteHTTPException(status_code=404)
        try:
            response = await super().get_response(path, scope)
            if normalized in ("", ".", "index.html") or response.headers.get("content-type", "").startswith("text/html"):
                response.headers.setdefault("Cache-Control", "no-cache")
            return response
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or normalized.startswith("assets/"):
                raise
            response = await super().get_response("index.html", scope)
            response.headers["Cache-Control"] = "no-cache"
            return response


def mount_frontend(target_app: FastAPI, dist_dir: Path | None = None) -> bool:
    """当存在前端构建产物且未禁用时，挂载单容器静态资源与 SPA 回退。"""

    if os.getenv("MAQA_SERVE_FRONTEND", "auto") == "0":
        return False
    resolved = Path(dist_dir or os.getenv("MAQA_FRONTEND_DIST_DIR") or Path(__file__).resolve().parents[1] / "frontend" / "dist")
    if not (resolved / "index.html").is_file():
        return False
    target_app.mount("/", SPAStaticFiles(directory=resolved, html=True), name="frontend")
    return True


mount_frontend(app)
