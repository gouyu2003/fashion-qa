"""Deterministic TXT/Markdown parsing and JSON-backed BM25 corpora."""
from __future__ import annotations

import hashlib
from bisect import bisect_left
import json
import re
from pathlib import Path
from typing import Any, Callable

from src.knowledge.bm25_retriever import BM25Retriever, tokenize, tokenize_mixed, HAN_RE

PARSER_VERSION = "text-v1"
INDEX_VERSION = "bm25-en-v1"
MAX_CHARS = 600
MAX_FILES = 50
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_CHUNKS = 20_000
TEXT_SUFFIXES = {".txt", ".md"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
BACKGROUND_SUFFIXES = {".pdf", *IMAGE_TYPES}
SUPPORTED_SUFFIXES = TEXT_SUFFIXES | BACKGROUND_SUFFIXES | {".csv", ".xlsx", ".docx", ".json"}
EXTRA_LOCATION_FIELDS = ("location_kind", "record_id", "sheet_name", "row_number", "page_number",
                         "media_type", "asset_filename", "extraction")
_EXPLICIT_IMAGE_RE = re.compile(r"^\s*[-*]\s+\*\*(?:图片|图片文件名|图档)\*\*\s*[:：]?\s*(.+?)\s*$", re.MULTILINE)
_FABRIC_CODE_RE = re.compile(r"^\s*[-*]\s+\*\*(?:卡号|款号|料号|货号)\*\*\s*[:：]?\s*(.+?)\s*$", re.MULTILINE)


def document_topic_title(filename: str) -> str:
    return re.sub(r'^\d+[\s._-]+', '', Path(filename).stem).strip()


class ImportFailure(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")


def validate_filename(filename: str) -> str:
    if (not filename or filename in {".", ".."} or filename.endswith((" ", "."))
            or any(char in '/\\:' or ord(char) < 32 for char in filename)):
        raise ImportFailure("invalid_filename", "文件名必须是普通文件名，不能包含路径。")
    suffix = Path(filename).suffix.lower()
    if suffix in {".doc", ".xls"}:
        raise ImportFailure("legacy_office_format", f"{filename}：暂不支持旧版 .doc/.xls 二进制格式，请先另存为 .docx/.xlsx 后上传。")
    if suffix not in SUPPORTED_SUFFIXES:
        raise ImportFailure("unsupported_format", f"{filename}：支持 TXT、MD、JSON、CSV、XLSX、DOCX、PDF、PNG、JPG、JPEG 和 WEBP。")
    return suffix


def validate_file_header(filename: str, raw: bytes, suffix: str) -> None:
    if suffix == ".json" and b"\x00" in raw:
        raise ImportFailure("invalid_json", f"{filename}：JSON 包含非文本内容。")
    if suffix == ".pdf" and b"%PDF-" not in raw[:1024]:
        raise ImportFailure("invalid_pdf", f"{filename}：文件不是有效的 PDF。")
    if suffix in {".xlsx", ".docx"} and not raw.startswith(b"PK\x03\x04"):
        raise ImportFailure("invalid_office_file", f"{filename}：文件不是有效的 Office 文档。")
    image_headers = {".png": b"\x89PNG\r\n\x1a\n", ".jpg": b"\xff\xd8\xff", ".jpeg": b"\xff\xd8\xff"}
    if ((suffix in image_headers and not raw.startswith(image_headers[suffix]))
            or (suffix == ".webp" and (raw[:4] != b"RIFF" or raw[8:12] != b"WEBP"))):
        raise ImportFailure("invalid_image", f"{filename}：图片内容与扩展名不匹配。")


def parse_document(filename: str, raw: bytes, *, vision=None) -> dict[str, Any]:
    suffix = validate_filename(filename)
    validate_file_size(filename, len(raw))
    validate_file_header(filename, raw, suffix)
    if suffix not in TEXT_SUFFIXES:
        from src.knowledge.parsers import parse_structured_document
        return parse_structured_document(filename, raw, suffix, vision=vision)
    return _parse_text(filename, raw)


def _parse_text(filename: str, raw: bytes) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ImportFailure("invalid_encoding", f"{filename}：请使用 UTF-8 编码。") from exc
    if not text.strip() or "\x00" in text:
        raise ImportFailure("empty_or_binary", f"{filename}：文件为空或包含非文本内容。")
    document_id = digest(filename.encode("utf-8") + b"\0" + raw)
    chunks: list[dict[str, Any]] = []
    newlines = [i for i, char in enumerate(text) if char == "\n"]
    headings: list[tuple[int, str]] = []
    start: int | None = None
    offset = 0
    fence: tuple[str, int] | None = None

    def flush(end: int) -> None:
        nonlocal start
        if start is None:
            return
        position = start
        while position < end:
            while position < end and text[position].isspace():
                position += 1
            if position >= end:
                break
            cut = min(end, position + MAX_CHARS)
            if cut < end:
                boundary = max((i for i in range(position + 1, cut + 1) if text[i - 1].isspace()), default=cut)
                cut = boundary
            stop = cut
            while stop > position and text[stop - 1].isspace():
                stop -= 1
            if stop > position:
                chunk_id = digest(f"{document_id}:{position}:{stop}:{PARSER_VERSION}".encode())
                chunks.append({
                    "document_id": document_id, "chunk_id": chunk_id,
                    "filename": filename, "heading_path": [h for _, h in headings],
                    "line_start": bisect_left(newlines, position) + 1,
                    "line_end": bisect_left(newlines, stop - 1) + 1,
                    "char_start": position, "char_end": stop,
                    "text": text[position:stop], "source_title": filename,
                })
            position = cut
        start = None

    for line in text.splitlines(keepends=True):
        fence_match = re.match(r"^ {0,3}(`{3,}|~{3,})", line) if filename.lower().endswith(".md") else None
        inside_fence = fence is not None
        if fence_match:
            marker = fence_match[1]
            if fence is None:
                fence = (marker[0], len(marker))
            elif marker[0] == fence[0] and len(marker) >= fence[1]:
                fence = None
        heading = (re.match(r"^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$", line.rstrip("\n"))
                   if filename.lower().endswith(".md") and not inside_fence and not fence_match else None)
        if heading or not line.strip():
            flush(offset)
            if heading:
                level, title = len(heading[1]), heading[2]
                headings[:] = [(depth, name) for depth, name in headings if depth < level]
                headings.append((level, title))
        elif start is None:
            start = offset
        offset += len(line)
    flush(len(text))
    if not chunks:
        raise ImportFailure("no_content", f"{filename}：没有可检索的正文。")
    return {"document_id": document_id, "filename": filename, "sha256": digest(raw),
            "size_bytes": len(raw), "text": text, "chunks": chunks}


def validate_file_size(filename: str, size: int) -> None:
    if size > MAX_FILE_BYTES:
        raise ImportFailure("file_too_large", f"{filename}：单文件不能超过 {MAX_FILE_BYTES // (1024 * 1024)} MiB。")


def validate_batch(files: list[tuple[str, bytes | Path]]) -> None:
    if not 1 <= len(files) <= MAX_FILES:
        raise ImportFailure("file_count", f"每次请选择 1 至 {MAX_FILES} 个文件。")
    sizes = [raw.stat().st_size if isinstance(raw, Path) else len(raw) for _, raw in files]
    if sum(sizes) > MAX_TOTAL_BYTES:
        raise ImportFailure("total_too_large", f"文件总大小不能超过 {MAX_TOTAL_BYTES // (1024 * 1024)} MiB。")
    if len({name.casefold() for name, _ in files}) != len(files):
        raise ImportFailure("duplicate_filename", "同一版本中不能有重复文件名。")
    for (name, raw), size in zip(files, sizes):
        suffix = validate_filename(name)
        validate_file_size(name, size)
        if isinstance(raw, Path):
            with raw.open('rb') as file:
                validate_file_header(name, file.read(1024), suffix)
        else:
            validate_file_header(name, raw, suffix)


def _link_batch_images(documents: list[dict[str, Any]],
                       image_files: list[tuple[str, str]]) -> set[str]:
    """Attach batch swatch images to matching structured record chunks by filename or fabric code."""
    if not image_files:
        return set()
    by_name = {name.casefold(): (name, mime) for name, mime in image_files}
    by_stem = {Path(name).stem.casefold(): (name, mime) for name, mime in image_files}
    stem_entries = [(Path(name).stem.casefold(), name, mime) for name, mime in image_files]
    linked: set[str] = set()
    for doc in documents:
        for chunk in doc["chunks"]:
            if chunk.get("asset_filename"):
                continue
            text = chunk.get("text") or ""
            matched: tuple[str, str] | None = None
            explicit = _EXPLICIT_IMAGE_RE.search(text)
            if explicit:
                ref = Path(explicit.group(1).strip()).name.casefold()
                matched = by_name.get(ref) or by_stem.get(Path(ref).stem.casefold())
            if matched is None:
                code_match = _FABRIC_CODE_RE.search(text)
                if code_match:
                    code = code_match.group(1).strip().casefold()
                    if code:
                        matched = by_stem.get(code)
                        if matched is None:
                            for stem_key, img_name, img_mime in stem_entries:
                                if any(stem_key.startswith(code + sep) for sep in ("_", "-", " ", ".")):
                                    matched = (img_name, img_mime)
                                    break
            if matched is not None:
                img_name, img_mime = matched
                chunk["asset_filename"] = img_name
                chunk["media_type"] = img_mime
                linked.add(img_name)
    return linked


def prepare_corpus(files: list[tuple[str, bytes | Path]], *, vision=None,
                   on_file: Callable[[int], None] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    validate_batch(files)
    ordered = sorted(files)
    non_images = [(name, raw) for name, raw in ordered if Path(name).suffix.lower() not in IMAGE_TYPES]
    images = [(name, raw) for name, raw in ordered if Path(name).suffix.lower() in IMAGE_TYPES]
    if vision is None and any(Path(name).suffix.lower() in BACKGROUND_SUFFIXES for name, _ in ordered):
        from src.knowledge.vision import VisionReader
        vision = VisionReader()
    documents = []
    chunk_count = 0
    processed = 0
    for name, raw in non_images:
        doc = parse_document(name, raw.read_bytes() if isinstance(raw, Path) else raw, vision=vision)
        documents.append(doc)
        chunk_count += len(doc['chunks'])
        if chunk_count > MAX_CHUNKS:
            raise ImportFailure("too_many_chunks", "片段数不能超过 20,000。")
        processed += 1
        if on_file:
            on_file(processed)

    linked_images = _link_batch_images(
        documents, [(name, IMAGE_TYPES[Path(name).suffix.lower()]) for name, _ in images],
    )
    if images:
        from src.knowledge.vision import open_image
    for name, raw in images:
        raw_bytes = raw.read_bytes() if isinstance(raw, Path) else raw
        suffix = Path(name).suffix.lower()
        media_type = IMAGE_TYPES[suffix]
        if name in linked_images:
            validate_file_size(name, len(raw_bytes))
            validate_file_header(name, raw_bytes, suffix)
            try:
                with open_image(raw_bytes, media_type):
                    pass
            except ImportFailure as exc:
                raise ImportFailure(exc.code, f"{name}：{exc}") from exc
            doc = {
                "document_id": digest(name.encode("utf-8") + b"\0" + raw_bytes),
                "filename": name,
                "sha256": digest(raw_bytes),
                "size_bytes": len(raw_bytes),
                "media_type": media_type,
                "asset_filename": name,
                "text": "",
                "chunks": [],
            }
        else:
            doc = parse_document(name, raw_bytes, vision=vision)
        documents.append(doc)
        chunk_count += len(doc['chunks'])
        if chunk_count > MAX_CHUNKS:
            raise ImportFailure("too_many_chunks", "片段数不能超过 20,000。")
        processed += 1
        if on_file:
            on_file(processed)

    documents.sort(key=lambda doc: doc["filename"])
    chunks = [chunk for doc in documents for chunk in doc["chunks"]]
    mixed = any(HAN_RE.search(c['text']) for c in chunks)
    tokenizer = tokenize_mixed if mixed else tokenize
    tokens = [tokenizer(c["filename"] + " " + " ".join(c["heading_path"]) + " " + c["text"]) for c in chunks]
    if not any(tokenizer(c["text"]) for c in chunks):
        raise ImportFailure("no_english_tokens", "材料没有可索引的中文、英文或数字。")
    parser_version = PARSER_VERSION if all(Path(doc['filename']).suffix.lower() in TEXT_SUFFIXES for doc in documents) else 'multi-format-v1'
    corpus = {"parser_version": parser_version, "max_chars": MAX_CHARS,
              "documents": [{k: v for k, v in doc.items() if k != "chunks"} for doc in documents],
              "chunks": chunks}
    index = {"index_version": 'bm25-zh-mixed-v1' if mixed else INDEX_VERSION,
             "tokenizer": 'cjk-character-bigram-v1' if mixed else "lowercase-ascii-alphanumeric",
             "corpus_sha256": digest(json_bytes(corpus)), "tokens": tokens}
    # Validate index construction before publishing any version.
    BM25Retriever.from_documents(chunks, tokens=tokens)
    return corpus, index


def load_corpus(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def corpus_retriever(record: dict[str, Any], source_id: str) -> BM25Retriever:
    chunks = [{**chunk, "source_id": source_id, "source_version": record["source_version"]}
              for chunk in record["chunks"]]
    version = record['index']['index_version']
    if version not in (INDEX_VERSION, 'bm25-zh-mixed-v1'):
        raise ImportFailure('unsupported_index', '不支持此索引版本，请使用匹配的运行版本。')
    return BM25Retriever.from_documents(chunks, tokens=record["index"]["tokens"],
                                       tokenizer=tokenize_mixed if version == 'bm25-zh-mixed-v1' else tokenize)
