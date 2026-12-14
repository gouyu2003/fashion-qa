"""Bounded multipart imports and previews of local user knowledge."""
from __future__ import annotations

from typing import Annotated
import os
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from src.knowledge.corpus import BACKGROUND_SUFFIXES, MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, ImportFailure
from src.knowledge.embedding import EmbeddingError, RetrievalMode, index_status, start_index
from src.knowledge.profile import load_or_build_profile, synthesize_semantic_profile
from src.knowledge.store import KnowledgeStore, embedding_root
from src.runtime.system import DEFAULT_CATALOG_PATH, lexical_retriever, pin_source_embedding, resolve_system, retriever_from_snapshot

router = APIRouter(prefix="/api/v1/knowledge")


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50, strict=True)
    retrieval_mode: RetrievalMode = 'bm25'

    @field_validator('query')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('请输入检索问题。')
        return value.strip()


@router.post('/sources/{source_id}/versions/{version}/search')
def search_source(source_id: str, version: int, body: SearchRequest, request: Request):
    try:
        source = get_store(request).resolve(scope(), source_id, version)
        source['source_type'] = 'document_corpus'
        if body.retrieval_mode != 'bm25':
            pin_source_embedding(source, required=True)
        retriever = retriever_from_snapshot({'source': source, 'retrieval_mode': body.retrieval_mode})
        score_type = {'bm25': 'BM25', 'embedding': '余弦', 'hybrid': 'RRF'}[body.retrieval_mode]
        return {'query': body.query, 'source_id': source_id, 'version': version,
                'index_version': source['index_version'], 'tokenizer': source['tokenizer'],
                'retrieval_mode': body.retrieval_mode, 'score_type': score_type,
                'items': retriever.search(body.query, top_k=body.top_k), 'top_k': body.top_k}
    except EmbeddingError as exc:
        raise HTTPException(status_code=422, detail={'code': exc.code, 'message': str(exc)}) from exc
    except ImportFailure as exc:
        raise HTTPException(status_code=404 if exc.code in {'source_not_found', 'version_not_ready'} else 422,
                            detail={'code': exc.code, 'message': str(exc)}) from exc


class EmbeddingSource(BaseModel):
    source_id: str = Field(min_length=1, max_length=120)
    source_version: int | None = Field(default=None, ge=1, strict=True)


def embedding_source(source_id, source_version):
    try:
        snapshot = resolve_system(source_id=source_id, source_version=source_version,
                                  catalog_path=os.getenv('MAQA_SYSTEM_CONFIG_PATH') or DEFAULT_CATALOG_PATH).snapshot()
        return lexical_retriever(snapshot['source'])
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get('/embedding-index')
def embedding_index_status(source_id: str, source_version: int | None = Query(default=None, ge=1)):
    retriever = embedding_source(source_id, source_version)
    try:
        return index_status(embedding_root(), retriever)
    except EmbeddingError as exc:
        return {'status': 'failed', 'error': str(exc)}


@router.post('/embedding-index', status_code=202)
def build_embedding_index(body: EmbeddingSource):
    retriever = embedding_source(body.source_id, body.source_version)
    try:
        return start_index(embedding_root(), retriever)
    except EmbeddingError as exc:
        raise HTTPException(status_code=422, detail={'code': exc.code, 'message': str(exc)}) from exc


def scope() -> str:
    # Legacy store signatures retain the first argument for CLI compatibility;
    # knowledge belongs to this local workspace, independent of any QA system.
    return 'local'


def get_store(request: Request) -> KnowledgeStore:
    return request.app.state.knowledge_store


def import_result(result: dict, *, background: bool):
    requested = result.get('import_version')
    version = next(v for v in result['versions'] if requested is None or v['version'] == requested)
    if version["status"] == "failed":
        return JSONResponse(status_code=422, content={"detail": {
            "source_id": result["source_id"], "version": version["version"],
            **version["error"],
        }})
    if background:
        return JSONResponse(status_code=202, content=result)
    return {key: value for key, value in result.items() if key != 'import_version'}


def upload_files(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    # Oversize reads are capped; the importer records a failed version.
    if len(files) > MAX_FILES:
        return [(file.filename or "", b"") for file in files[:MAX_FILES + 1]]
    loaded = []
    remaining = MAX_TOTAL_BYTES + 1
    for file in files:
        raw = file.file.read(min(MAX_FILE_BYTES + 1, remaining))
        loaded.append((file.filename or "", raw))
        remaining -= len(raw)
        if remaining == 0:
            break
    return loaded


def import_materials(request: Request, name: str | None, files: list[UploadFile], source_id: str | None = None):
    store = get_store(request)
    loaded = upload_files(files)
    background = any(Path(filename).suffix.lower() in BACKGROUND_SUFFIXES for filename, _ in loaded)
    if background:
        return import_result(store.import_in_background(scope(), name, loaded, source_id), background=True)
    return import_result(store.import_files(scope(), name, loaded, source_id, report_version=True), background=False)


def upload_error(exc: ImportFailure) -> HTTPException:
    status = {'source_not_found': 404, 'imports_busy': 409}.get(exc.code, 422)
    return HTTPException(status_code=status, detail={'code': exc.code, 'message': str(exc)})


@router.post("/sources")
def create_source(request: Request, name: Annotated[str, Form()], files: Annotated[list[UploadFile], File()]):
    try:
        return import_materials(request, name, files)
    except ImportFailure as exc:
        raise upload_error(exc) from exc


@router.get("/sources")
def list_sources(request: Request):
    return {"items": get_store(request).list_sources(scope())}


@router.get("/sources/{source_id}")
def source_detail(source_id: str, request: Request):
    try:
        return get_store(request).detail(scope(), source_id)
    except ImportFailure as exc:
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": str(exc)}) from exc


@router.delete("/sources/{source_id}")
def delete_source(source_id: str, request: Request):
    try:
        get_store(request).delete_source(scope(), source_id)
        return {"source_id": source_id, "deleted": True}
    except ImportFailure as exc:
        raise HTTPException(status_code=409 if exc.code == "source_importing" else 404,
                            detail={"code": exc.code, "message": str(exc)}) from exc


@router.post("/sources/{source_id}/versions")
def add_version(source_id: str, request: Request, files: Annotated[list[UploadFile], File()]):
    try:
        return import_materials(request, None, files, source_id)
    except ImportFailure as exc:
        raise upload_error(exc) from exc


@router.get("/sources/{source_id}/versions/{version}/chunks")
def source_chunks(source_id: str, version: int, request: Request,
                  limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    try:
        return get_store(request).chunks(scope(), source_id, version, limit, offset)
    except ImportFailure as exc:
        raise HTTPException(status_code=404 if exc.code in {"source_not_found", "version_not_ready"} else 422,
                            detail={"code": exc.code, "message": str(exc)}) from exc


@router.get('/sources/{source_id}/versions/{version}/files/{filename}', response_class=FileResponse)
def source_image(source_id: str, version: int, filename: str, request: Request, thumbnail: bool = False):
    try:
        asset, media_type = get_store(request).image_asset(scope(), source_id, version, filename, thumbnail)
    except ImportFailure as exc:
        raise HTTPException(status_code=404, detail='图片不存在或该版本尚不可用。') from exc
    return FileResponse(asset, media_type=media_type, headers={
        'Cache-Control': 'private, no-store, no-transform',
        'X-Content-Type-Options': 'nosniff',
    })


@router.post('/sources/{source_id}/versions/{version}/profile')
def build_source_profile(source_id: str, version: int, request: Request):
    from src.llm import DEFAULT_GENERATION_MODEL
    store = get_store(request)
    try:
        source = store.resolve(scope(), source_id, version)
        source['source_type'] = 'document_corpus'
        base_profile = load_or_build_profile(source)
        if base_profile is None:
            raise ImportFailure('profile_unavailable', '当前知识源版本暂不支持生成语义画像。')
        model_name = os.getenv('DEEPSEEK_MODEL', '').strip() or DEFAULT_GENERATION_MODEL
        enriched = synthesize_semantic_profile(base_profile, {
            'model_name': model_name, 'temperature': 0.0, 'max_tokens': 1024,
        })
        store.update_version_profile(scope(), source_id, version, enriched)
        return {'source_id': source_id, 'version': version, 'profile': enriched}
    except ImportFailure as exc:
        raise HTTPException(status_code=404 if exc.code in {'source_not_found', 'version_not_ready'} else 422,
                            detail={'code': exc.code, 'message': str(exc)}) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={'code': 'profile_generation_failed', 'message': str(exc)}) from exc
