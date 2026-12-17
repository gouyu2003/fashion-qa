"""Local, versioned knowledge imports shared by HTTP and CLI."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing, ExitStack
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import BoundedSemaphore
from typing import Any, Iterator
from uuid import uuid4
from src.observability import observe, current_observer
from src.process_lock import process_lock
from contextvars import ContextVar

from src.knowledge.corpus import (
    ImportFailure, digest, json_bytes, load_corpus, prepare_corpus,
    corpus_retriever, validate_batch, validate_filename, IMAGE_TYPES,
)
from src.knowledge.profile import build_deterministic_profile
from src.paths import resolve_runtime_path, to_portable_path

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data" / "knowledge"
_cache_loaded = ContextVar('knowledge_cache_loaded', default=False)


def embedding_root() -> Path:
    return Path(os.getenv("MAQA_KNOWLEDGE_DIR") or DEFAULT_ROOT).resolve() / "embeddings"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@lru_cache(maxsize=8)
def _cached_retriever(corpus_path: str, index_path: str, corpus_hash: str,
                      index_hash: str, source_id: str, version: int):
    _cache_loaded.set(True)
    record = load_corpus(Path(corpus_path))
    record["index"] = load_corpus(Path(index_path))
    record["source_version"] = version
    return corpus_retriever(record, source_id)


class KnowledgeStore:
    def __init__(self, root: Path | str | None = None):
        self.root = Path(root or os.getenv("MAQA_KNOWLEDGE_DIR") or DEFAULT_ROOT).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.database = self.root / "knowledge.sqlite3"
        self.import_workers = ThreadPoolExecutor(max_workers=1, thread_name_prefix='knowledge-import')
        self.import_slots = BoundedSemaphore(2)
        # SQLite backup includes committed WAL contents, unlike copying the file.
        if self.database.exists():
            with closing(sqlite3.connect(self.database)) as existing:
                version = existing.execute("PRAGMA user_version").fetchone()[0]
                has_sources = existing.execute("SELECT 1 FROM sqlite_master WHERE name='sources'").fetchone()
                if has_sources and version < 3:
                    migration = "workspace" if version < 2 else "deletion"
                    backup = self.root / f"knowledge.pre-{migration}-{datetime.now().strftime('%Y%m%d%H%M%S%f')}.sqlite3"
                    with closing(sqlite3.connect(backup)) as target:
                        existing.backup(target)
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 3:
                raise RuntimeError("不支持的知识库数据库版本")
            if version == 3:
                return
            db.execute("BEGIN IMMEDIATE")
            for statement in (
                "CREATE TABLE IF NOT EXISTS sources (source_id TEXT PRIMARY KEY, system_id TEXT NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS versions (source_id TEXT NOT NULL REFERENCES sources(source_id), version INTEGER NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', error TEXT, PRIMARY KEY (source_id, version))",
                "CREATE TABLE IF NOT EXISTS bindings (system_id TEXT NOT NULL, agent_id TEXT NOT NULL, source_id TEXT NOT NULL REFERENCES sources(source_id), PRIMARY KEY (system_id, agent_id, source_id))",
            ):
                db.execute(statement)
            columns = {row[1] for row in db.execute("PRAGMA table_info(sources)")}
            if "workspace_id" not in columns:
                db.execute("ALTER TABLE sources ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'local'")
            if "deleted_at" not in columns:
                db.execute("ALTER TABLE sources ADD COLUMN deleted_at TEXT")
            db.execute("PRAGMA user_version = 3")

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def recover_interrupted(self) -> None:
        with self.connection() as db:
            pending = db.execute("SELECT source_id, version FROM versions WHERE status='importing'").fetchall()
        for source_id, version in pending:
            folder = self.root / source_id / str(version)
            with ExitStack() as lease:
                try:
                    lease.enter_context(process_lock(folder))
                except ValueError:
                    continue
                self._fail_import(source_id, version, ImportFailure(
                    "import_interrupted", "上次导入被中断，请重新导入整套文件。"))

    def close(self) -> None:
        self.import_workers.shutdown()

    def _reserve_import(self, system_id, name, source_id, lease, total_files=None):
        if source_id is None:
            if not name or not name.strip() or len(name.strip()) > 100:
                raise ImportFailure("invalid_name", "知识源名称需为 1 至 100 个字符。")
            source_id = "user_" + uuid4().hex
        else:
            self.detail(system_id, source_id)
            name = None
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if name is not None:
                db.execute("INSERT INTO sources (source_id, system_id, name, created_at) VALUES (?, ?, ?, ?)",
                           (source_id, system_id, name.strip(), now()))
            elif not db.execute("SELECT 1 FROM sources WHERE source_id=? AND workspace_id='local' AND deleted_at IS NULL",
                                (source_id,)).fetchone():
                # Recheck under the write lock: deletion may have won after detail().
                raise ImportFailure("source_not_found", "知识源不存在或已删除，请重新选择导入目标。")
            version = db.execute("SELECT COALESCE(MAX(version), 0)+1 FROM versions WHERE source_id=?",
                                 (source_id,)).fetchone()[0]
            lease.enter_context(process_lock(self.root / source_id / str(version)))
            progress = {} if total_files is None else {'processed_files': 0, 'total_files': total_files}
            db.execute("INSERT INTO versions (source_id, version, status, created_at, metadata) "
                       "VALUES (?, ?, 'importing', ?, ?)", (source_id, version, now(), json.dumps(progress)))
        return source_id, version

    def import_files(self, system_id: str, name: str | None,
                     files: list[tuple[str, bytes]], source_id: str | None = None,
                     *, report_version: bool = False) -> dict[str, Any]:
        with ExitStack() as lease:
            source_id, version = self._reserve_import(system_id, name, source_id, lease)
            self._publish_import(system_id, source_id, version, files)
        result = self.detail(system_id, source_id)
        return {**result, 'import_version': version} if report_version else result

    def import_in_background(self, system_id, name, files, source_id=None):
        if not self.import_slots.acquire(blocking=False):
            raise ImportFailure('imports_busy', '后台有资料正在导入，请稍后重试。')
        scheduled = False
        try:
            with ExitStack() as lease:
                source_id, version = self._reserve_import(system_id, name, source_id, lease, len(files))
                try:
                    validate_batch(files)
                    originals = self.root / source_id / str(version) / "originals"
                    originals.mkdir(exist_ok=True)
                    staged = []
                    for filename, raw in files:
                        document_id = digest(filename.encode('utf-8') + b'\0' + raw)
                        path = originals / (document_id + Path(filename).suffix.lower())
                        path.write_bytes(raw)
                        staged.append((filename, path))
                    accepted = {**self.detail(system_id, source_id), 'import_version': version}
                    owner = lease.pop_all()
                    try:
                        self.import_workers.submit(self._run_background, system_id, source_id, version, staged, owner)
                    except Exception:
                        lease.callback(owner.close)
                        raise
                    scheduled = True
                    return accepted
                except Exception as exc:
                    self._fail_import(source_id, version, exc)
                    return {**self.detail(system_id, source_id), 'import_version': version}
        finally:
            if not scheduled:
                self.import_slots.release()

    def _run_background(self, system_id, source_id, version, files, lease):
        try:
            with lease:
                self._publish_import(system_id, source_id, version, files, background=True)
        finally:
            self.import_slots.release()

    def _publish_import(self, system_id, source_id, version, files, *, background=False):
        folder = self.root / source_id / str(version)

        def progress(processed):
            with self.connection() as db:
                db.execute("UPDATE versions SET metadata=? WHERE source_id=? AND version=? AND status='importing'",
                           (json.dumps({'processed_files': processed, 'total_files': len(files)}), source_id, version))

        try:
            if background:
                corpus, index = prepare_corpus(files, on_file=progress)
            else:
                corpus, index = prepare_corpus(files)
            originals = folder / "originals"
            originals.mkdir(exist_ok=True)
            raw_by_name = dict(files)
            file_metadata = []
            for doc in corpus["documents"]:
                original_name = doc["document_id"] + Path(doc["filename"]).suffix.lower()
                raw = raw_by_name[doc["filename"]]
                if isinstance(raw, bytes):
                    (originals / original_name).write_bytes(raw)
                if media_type := doc.get('media_type'):
                    from src.knowledge.vision import image_derivative
                    thumbnail = image_derivative(raw if isinstance(raw, bytes) else raw.read_bytes(), media_type, thumbnail=True)
                    (originals / f'{doc["document_id"]}.preview.png').write_bytes(thumbnail)
                file_metadata.append({k: v for k, v in doc.items() if k != "text"} | {"original_name": original_name})
            corpus_raw, index_raw = json_bytes(corpus), json_bytes(index)
            (folder / "corpus.json").write_bytes(corpus_raw)
            (folder / "index.json").write_bytes(index_raw)
            with self.connection() as db:
                source_row = db.execute("SELECT name FROM sources WHERE source_id=?", (source_id,)).fetchone()
            profile = build_deterministic_profile(corpus, name=source_row["name"] if source_row else "")
            metadata = {
                "files": file_metadata, "file_count": len(file_metadata),
                "chunk_count": len(corpus["chunks"]), "corpus_sha256": digest(corpus_raw),
                "index_sha256": digest(index_raw), "parser_version": corpus["parser_version"],
                "max_chars": corpus["max_chars"], "index_version": index["index_version"],
                "tokenizer": index["tokenizer"], "profile": profile,
            }
            if background:
                metadata.update(processed_files=len(files), total_files=len(files))
            with self.connection() as db:
                db.execute("UPDATE versions SET status='ready', metadata=? WHERE source_id=? AND version=?",
                           (json.dumps(metadata), source_id, version))
                db.execute("INSERT OR IGNORE INTO bindings VALUES (?, 'retriever_v0', ?)", (system_id, source_id))
        except Exception as exc:
            self._fail_import(source_id, version, exc)

    def _fail_import(self, source_id, version, exc):
        error = {"code": exc.code if isinstance(exc, ImportFailure) else "index_or_storage_error",
                 "message": str(exc) if isinstance(exc, ImportFailure) else "解析、索引或保存失败，请检查材料和本地存储后重新导入。"}
        with self.connection() as db:
            failed = db.execute("UPDATE versions SET status='failed', error=? "
                                "WHERE source_id=? AND version=? AND status='importing'",
                                (json.dumps(error), source_id, version)).rowcount
        if failed:
            folder = self.root / source_id / str(version)
            originals = folder / 'originals'
            try:
                if originals.is_dir() and originals.resolve().parent == folder.resolve():
                    for entry in originals.iterdir():
                        if entry.is_file():
                            entry.unlink()
                    originals.rmdir()
                for name in ('corpus.json', 'index.json'):
                    (folder / name).unlink(missing_ok=True)
            except OSError:
                # Failed versions are invisible to readers even if a local file cannot be removed.
                pass

    def detail(self, system_id: str, source_id: str) -> dict[str, Any]:
        with self.connection() as db:
            source = db.execute("SELECT * FROM sources WHERE source_id=? AND workspace_id='local' AND deleted_at IS NULL", (source_id,)).fetchone()
            if source is None:
                raise ImportFailure("source_not_found", f"未知 source_id: {source_id}，未找到当前工作区的用户知识源。")
            rows = db.execute("SELECT * FROM versions WHERE source_id=? ORDER BY version DESC", (source_id,)).fetchall()
        versions = [{"version": row["version"], "status": row["status"], "created_at": row["created_at"],
                     **json.loads(row["metadata"]), "error": json.loads(row["error"]) if row["error"] else None}
                    for row in rows]
        current = next((v for v in versions if v["status"] == "ready"), None)
        return {"source_id": source_id, "name": source["name"], "created_at": source["created_at"],
                "status": versions[0]["status"] if versions else "importing",
                "current_version": current["version"] if current else None,
                "file_count": current.get("file_count", 0) if current else 0,
                "chunk_count": current.get("chunk_count", 0) if current else 0,
                "versions": versions}

    def list_sources(self, system_id: str) -> list[dict[str, Any]]:
        with self.connection() as db:
            ids = db.execute("SELECT source_id FROM sources WHERE workspace_id='local' AND deleted_at IS NULL ORDER BY created_at DESC").fetchall()
        items = []
        for row in ids:
            try:
                items.append(self.detail(system_id, row[0]))
            except ImportFailure as exc:
                if exc.code != "source_not_found":
                    raise
        return items

    def delete_source(self, system_id: str, source_id: str) -> None:
        """Remove from future selection; immutable artifacts still serve saved snapshots."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute("SELECT deleted_at FROM sources WHERE source_id=? AND workspace_id='local'",
                                (source_id,)).fetchone()
            if source is None:
                raise ImportFailure("source_not_found", "知识源不存在。")
            if source["deleted_at"] is not None:
                return  # Retried DELETE is idempotent.
            if db.execute("SELECT 1 FROM versions WHERE source_id=? AND status='importing'", (source_id,)).fetchone():
                raise ImportFailure("source_importing", "知识源正在导入，请等待完成后再删除。")
            db.execute("UPDATE sources SET deleted_at=? WHERE source_id=?", (now(), source_id))
            db.execute("DELETE FROM bindings WHERE source_id=?", (source_id,))

    def resolve(self, system_id: str, source_id: str, version: int | None = None) -> dict[str, Any]:
        detail = self.detail(system_id, source_id)
        selected = version if version is not None else detail["current_version"]
        entry = next((v for v in detail["versions"] if v["version"] == selected and v["status"] == "ready"), None)
        if entry is None:
            raise ImportFailure("version_not_ready", "知识源版本不存在或尚未就绪。")
        folder = self.root / source_id / str(selected)
        snapshot = {"source_id": source_id, "name": detail["name"], "version": selected,
                    "resolved_path": to_portable_path(folder / "corpus.json", kind="knowledge"),
                    "index_path": to_portable_path(folder / "index.json", kind="knowledge"),
                    "sha256": entry["corpus_sha256"], **{k: v for k, v in entry.items()
                    if k not in {"status", "created_at", "error", "version"}}}
        verify_snapshot(snapshot)
        return snapshot

    def update_version_profile(self, system_id: str, source_id: str, version: int, profile: dict[str, Any]) -> dict[str, Any]:
        self.detail(system_id, source_id)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status, metadata FROM versions WHERE source_id=? AND version=?",
                             (source_id, version)).fetchone()
            if row is None or row["status"] != "ready":
                raise ImportFailure("version_not_ready", "知识源版本不存在或尚未就绪。")
            metadata = json.loads(row["metadata"])
            metadata["profile"] = profile
            db.execute("UPDATE versions SET metadata=? WHERE source_id=? AND version=?",
                       (json.dumps(metadata, ensure_ascii=False), source_id, version))
        return self.detail(system_id, source_id)

    def chunks(self, system_id: str, source_id: str, version: int, limit: int, offset: int) -> dict[str, Any]:
        snapshot = self.resolve(system_id, source_id, version)
        items = load_corpus(resolve_runtime_path(snapshot["resolved_path"], kind="knowledge"))["chunks"]
        return {"items": items[offset:offset + limit], "total": len(items), "limit": limit, "offset": offset}

    def image_asset(self, system_id: str, source_id: str, version: int, filename: str,
                    thumbnail: bool = False) -> tuple[Path, str]:
        missing = ImportFailure('asset_not_found', '图片不存在或该版本尚不可用。')
        try:
            suffix = validate_filename(filename)
        except ImportFailure:
            raise missing from None
        media_type = IMAGE_TYPES.get(suffix)
        if not media_type:
            raise missing
        detail = self.detail(system_id, source_id)
        entry = next((row for row in detail['versions'] if row['version'] == version and row['status'] == 'ready'), None)
        files = entry.get('files', []) if entry else []
        doc = next((item for item in files if item['filename'] == filename and item.get('media_type') == media_type), None)
        if not doc or not re.fullmatch(r'[0-9a-f]{64}', doc.get('document_id', '')):
            raise missing
        original_name = doc['document_id'] + suffix
        if doc.get('original_name') != original_name:
            raise missing
        directory = self.root / source_id / str(version) / 'originals'
        asset = directory / (f'{doc["document_id"]}.preview.png' if thumbnail else original_name)
        if not asset.is_file() or asset.resolve() != asset or not asset.is_relative_to(self.root):
            raise missing
        if not thumbnail:
            try:
                with asset.open('rb') as file:
                    if file_digest(file, 'sha256').hexdigest() != doc['sha256']:
                        raise missing
            except OSError:
                raise missing from None
        return asset, 'image/png' if thumbnail else media_type


def verify_snapshot(source: dict[str, Any]) -> None:
    try:
        corpus_path = resolve_runtime_path(source["resolved_path"], kind="knowledge")
        if digest(corpus_path.read_bytes()) != source["sha256"]:
            raise ValueError("corpus hash")
        index_path = resolve_runtime_path(source["index_path"], kind="knowledge")
        if digest(index_path.read_bytes()) != source["index_sha256"]:
            raise ValueError("index hash")
        for doc in source["files"]:
            with (corpus_path.parent / "originals" / doc["original_name"]).open('rb') as raw:
                if file_digest(raw, 'sha256').hexdigest() != doc["sha256"]:
                    raise ValueError("original hash")
    except (OSError, ValueError, KeyError) as exc:
        raise ImportFailure("artifact_changed", "知识源文件或索引缺失、内容已改变，请重新导入材料。") from exc


def retriever_from_corpus_snapshot(source: dict[str, Any]):
    token = _cache_loaded.set(False)
    try:
        with observe('knowledge_load', source_id=source['source_id']):
            verify_snapshot(source)
            corpus_path = str(resolve_runtime_path(source["resolved_path"], kind="knowledge"))
            index_path = str(resolve_runtime_path(source["index_path"], kind="knowledge"))
            result = _cached_retriever(corpus_path, index_path, source["sha256"],
                                       source["index_sha256"], source["source_id"], source["version"])
            observer = current_observer.get()
            if observer:
                observer.emit('cache_lookup', source_id=source['source_id'], cache_hit=not _cache_loaded.get())
            return result
    finally:
        _cache_loaded.reset(token)
