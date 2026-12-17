"""Cross-platform path portability and legacy Windows-to-Linux path mapping."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]")


def knowledge_root() -> Path:
    return Path(os.getenv("MAQA_KNOWLEDGE_DIR") or PROJECT_ROOT / "data" / "knowledge").resolve()


def systems_root() -> Path:
    return Path(os.getenv("MAQA_SYSTEMS_DIR") or PROJECT_ROOT / "data" / "systems").resolve()


def protocols_root() -> Path:
    return Path(os.getenv("MAQA_PROTOCOLS_DIR") or PROJECT_ROOT / "data" / "protocols").resolve()


def evaluations_root() -> Path:
    return Path(os.getenv("MAQA_EVALUATIONS_DIR") or PROJECT_ROOT / "data" / "evaluations").resolve()


def experiments_root() -> Path:
    return Path(os.getenv("MAQA_EXPERIMENTS_DIR") or PROJECT_ROOT / "data" / "experiments").resolve()


_ROOT_RESOLVERS = (
    ("data/knowledge/", knowledge_root),
    ("data/systems/", systems_root),
    ("data/protocols/", protocols_root),
    ("data/evaluations/", evaluations_root),
    ("data/experiments/", experiments_root),
    ("system-design/", lambda: (PROJECT_ROOT / "system-design").resolve()),
    ("data/", lambda: (PROJECT_ROOT / "data").resolve()),
)


def _is_windows_abs(text: str) -> bool:
    return bool(_WINDOWS_DRIVE_RE.match(text)) or text.startswith("\\\\")


def _is_foreign_abs(text: str) -> bool:
    if os.name == "nt":
        return text.startswith("/")
    return _is_windows_abs(text)


def _safe_relative_subpath(rel: str) -> str:
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"非法相对路径: {rel}")
    return rel


def resolve_runtime_path(raw: str | Path, *, kind: str | None = None) -> Path:
    """Resolve stored relative, native, or cross-OS absolute paths onto the active host/container."""

    text = str(raw or "").strip()
    if not text:
        return Path("")

    posix = text.replace("\\", "/")
    is_abs = _is_windows_abs(text) or text.startswith("/")

    if not is_abs:
        for marker, resolver in _ROOT_RESOLVERS:
            if posix.startswith(marker):
                rel = _safe_relative_subpath(posix[len(marker):])
                return resolver() / rel
        if kind == "knowledge":
            candidate = PROJECT_ROOT / posix
            if not candidate.exists():
                alt = knowledge_root() / posix
                if alt.exists():
                    return alt
        return (PROJECT_ROOT / posix).resolve()

    if not _is_foreign_abs(text):
        local = Path(text)
        if local.exists():
            return local

    lowered = posix.lower()
    for marker, resolver in _ROOT_RESOLVERS:
        needle = "/" + marker
        idx = lowered.rfind(needle)
        if idx != -1:
            rel = _safe_relative_subpath(posix[idx + len(needle):])
            return resolver() / rel

    if _is_windows_abs(text):
        parts = PureWindowsPath(text).parts
        joined = "/".join(parts[1:]) if parts else posix
        for marker, resolver in _ROOT_RESOLVERS:
            if joined.lower().startswith(marker):
                rel = _safe_relative_subpath(joined[len(marker):])
                return resolver() / rel

    return Path(text)


def to_portable_path(path: str | Path, *, kind: str | None = None) -> str:
    """Prefer a POSIX path relative to PROJECT_ROOT for workspace data/ and system-design/."""

    resolved = resolve_runtime_path(path, kind=kind)
    try:
        resolved = resolved.resolve()
    except OSError:
        pass
    for portable_root in (PROJECT_ROOT / "data", PROJECT_ROOT / "system-design"):
        if resolved.is_relative_to(portable_root):
            return resolved.relative_to(PROJECT_ROOT).as_posix()
    return str(resolved)


def normalize_source_paths(source: dict[str, Any]) -> dict[str, Any]:
    """Normalize persisted file paths inside one source snapshot to portable relative paths."""

    kind = "knowledge" if source.get("source_type") == "document_corpus" else None
    for key in ("resolved_path", "index_path"):
        value = source.get(key)
        if isinstance(value, str) and value:
            source[key] = to_portable_path(value, kind=kind)
    embedding_index = source.get("embedding_index")
    if isinstance(embedding_index, dict):
        vector_path = embedding_index.get("vector_path")
        if isinstance(vector_path, str) and vector_path:
            embedding_index["vector_path"] = to_portable_path(vector_path, kind="knowledge")
    return source


def normalize_snapshot_paths(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Normalize all source paths inside a system snapshot before fingerprinting/saving."""

    if isinstance(snapshot.get("source"), dict):
        normalize_source_paths(snapshot["source"])
    if isinstance(snapshot.get("sources"), dict):
        for source in snapshot["sources"].values():
            if isinstance(source, dict):
                normalize_source_paths(source)
    return snapshot
