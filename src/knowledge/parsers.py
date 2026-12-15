"""Normalize spreadsheets, Word, PDF and images into location-aware corpus chunks."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
import csv
from dataclasses import dataclass, field
from io import BytesIO, StringIO
from itertools import chain, islice
import json
import re
from threading import Lock
import unicodedata
from zipfile import BadZipFile, ZipFile

from src.knowledge.corpus import IMAGE_TYPES, MAX_CHARS, MAX_CHUNKS, ImportFailure, digest
from src.knowledge.vision import VisionReader, open_image

PDFIUM_LOCK = Lock()
MAX_PDF_PAGES = 500
MAX_SCAN_PAGES = 24
MAX_OFFICE_EXPANDED_BYTES = 128 * 1024 * 1024
MAX_SHEET_COLUMNS = 256
FIELD_NAMES = {
    '卡号': ('卡号', '料号', '面料编号', '面料货号', '货号', '款号', 'fabriccode', 'itemno', 'sku'),
    '面料名称': ('面料名称', '面料', '品名', '产品名称', 'fabricname'),
    '颜色': ('颜色', '色号', 'colour', 'color'),
    '成分': ('成分', '纤维成分', 'composition'),
    '克重': ('克重', '平方米克重', 'gsm', 'weight'),
    '门幅': ('门幅', '幅宽', '有效门幅', 'width'),
    '手感与透感': ('手感与透感',),
    '手感': ('手感',),
    '透感': ('透感',),
    '洗护条件': ('洗护条件', '洗护', '护理方式', '洗涤方式', '洗标', 'care'),
    '英文成分': ('英文成分', 'englishcomposition', 'encomposition'),
    '面料分类': ('面料分类', '分类', 'category', 'fabriccategory'),
    '工艺': ('工艺', 'process', 'craft'),
    '厚薄': ('厚薄', 'thickness'),
    '供应类型': ('供应类型', 'supplytype'),
    '规格': ('规格', 'spec', 'specification'),
    '密度与织法': ('密度与织法', '密度', '织法', 'density', 'densityweave'),
    '参考单价': ('参考单价', '参考价格', '单价', 'price', 'unitprice'),
    '产地': ('产地', 'origin'),
    '发货地': ('发货地', 'shipfrom'),
    '供应商': ('供应商', 'supplier', 'vendor'),
    '发布时间': ('发布时间', 'publishedat'),
    '详情链接': ('详情链接', '链接', 'detailurl', 'url', 'link'),
    '图片': ('图片', '图片文件名', '图档', 'image', 'imagefile', 'imagefilename', 'photo'),
}
FIELD_ALIASES = {alias: name for name, aliases in FIELD_NAMES.items() for alias in aliases}
PLACEHOLDER_VALUES = frozenset({'', '-', '--', '---', '—', '–', 'n/a', 'na', 'null', 'none'})


def _is_placeholder(value: str) -> bool:
    return unicodedata.normalize('NFKC', value).strip().casefold() in PLACEHOLDER_VALUES


@dataclass
class Block:
    text: str
    headings: list[str]
    location: dict = field(default_factory=dict)


def _header(label: str) -> tuple[str, str]:
    label = label.strip().rstrip(':：')
    match = re.fullmatch(r'(.*?)\s*[(（]([^()（）]+)[)）]', label)
    name, unit = (match[1], match[2].strip()) if match else (label, '')
    key = re.sub(r'[\s_-]+', '', unicodedata.normalize('NFKC', name)).casefold()
    canonical = FIELD_ALIASES.get(key)
    return (canonical, unit) if canonical else (label, '')


def _cell(value) -> str:
    return ' / '.join(str(value).splitlines()).strip() if value is not None else ''


def _with_unit(value: str, unit: str) -> str:
    if unit and unicodedata.normalize('NFKC', unit).casefold() not in unicodedata.normalize('NFKC', value).casefold():
        return f'{value} {unit}'
    return value


def _table_records(rows: Iterable[tuple[int, tuple]]) -> Iterator[tuple[int, str]]:
    entries = ((i, tuple(_cell(value) for value in values)) for i, values in rows)
    entries = ((i, cells) for i, cells in entries if any(cells))
    sample = list(islice(entries, 16))
    if not sample:
        return
    widths = [sum(bool(cell) for cell in cells) for _, cells in sample]
    rich = [index for index, (_, cells) in enumerate(sample)
            if sum(_header(cell)[0] in FIELD_NAMES for cell in cells if cell) >= 2]
    header_index = rich[0] if rich else next((i for i, size in enumerate(widths) if size >= 2), 0)
    headers = sample[header_index][1]
    for index, cells in chain(sample[header_index + 1:], entries):
        if cells == headers:
            continue
        fields = []
        used = set()
        for column, value in enumerate(cells):
            if not value or _is_placeholder(value):
                continue
            label, unit = _header(headers[column]) if column < len(headers) else ('', '')
            label = label or f'列 {column + 1}'
            if label in used:
                label = f'{label}（列 {column + 1}）'
            used.add(label)
            fields.append(f'- **{label.replace("*", "")}** {_with_unit(value, unit)}')
        if fields:
            yield index, '\n'.join(fields)


def _sheet_blocks(rows, sheet: str) -> Iterator[Block]:
    for row, text in _table_records(rows):
        yield Block(text, [sheet, f'第 {row} 行'], {
            'location_kind': 'row', 'sheet_name': sheet, 'row_number': row,
            'record_id': f'{sheet}:{row}',
        })


def _csv_blocks(raw: bytes) -> Iterator[Block]:
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('gb18030')
    if '\x00' in text:
        raise ImportFailure('invalid_csv', 'CSV 包含非文本内容。')
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(StringIO(text, newline=''), dialect, strict=True)

    def rows():
        while True:
            start = reader.line_num + 1
            cells = next(reader, None)
            if cells is None:
                return
            if len(cells) > MAX_SHEET_COLUMNS:
                raise ImportFailure('too_many_columns', f'表格最多支持 {MAX_SHEET_COLUMNS} 列。')
            yield start, cells

    yield from _sheet_blocks(rows(), 'CSV')


def _json_value(value) -> str:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return ' / '.join(value.splitlines()).strip()
    if isinstance(value, list):
        parts = [item for item in (_json_value(v) for v in value) if item and not _is_placeholder(item)]
        return ', '.join(parts)
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            formatted = _json_value(v)
            if formatted and not _is_placeholder(formatted):
                parts.append(f'{str(k).strip()}: {formatted}')
        return '; '.join(parts)
    return str(value).strip()


def _json_blocks(raw: bytes) -> Iterator[Block]:
    text = raw.decode('utf-8-sig')
    if '\x00' in text:
        raise ImportFailure('invalid_json', 'JSON 包含非文本内容。')
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ImportFailure('invalid_json', f'JSON 语法无效（第 {exc.lineno} 行）。') from exc
    if isinstance(payload, dict):
        wrapped = next(
            (payload[key] for key in ('records', 'items', 'data', 'fabrics', 'rows', 'list')
             if isinstance(payload.get(key), list) and payload[key]
             and all(isinstance(entry, dict) for entry in payload[key])),
            None,
        )
        items = wrapped if wrapped is not None else ([payload] if payload else [])
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    if not items:
        raise ImportFailure('no_content', 'JSON 中没有可检索的记录。')
    for index, item in enumerate(items, 1):
        if isinstance(item, dict):
            fields = []
            used = set()
            for raw_key, raw_value in item.items():
                value = _json_value(raw_value)
                if not value or _is_placeholder(value):
                    continue
                label, unit = _header(str(raw_key))
                label = label or str(raw_key).strip() or f'字段 {len(fields) + 1}'
                if label in used:
                    label = f'{label}（{raw_key}）'
                used.add(label)
                fields.append(f'- **{label.replace("*", "")}** {_with_unit(value, unit)}')
            if fields:
                yield Block('\n'.join(fields), ['JSON', f'第 {index} 条'], {
                    'location_kind': 'row', 'row_number': index, 'record_id': f'json:{index}',
                })
        else:
            value = _json_value(item)
            if value and not _is_placeholder(value):
                yield Block(value, ['JSON', f'第 {index} 条'], {
                    'location_kind': 'row', 'row_number': index, 'record_id': f'json:{index}',
                })


def _office_container(raw: bytes) -> BytesIO:
    stream = BytesIO(raw)
    with ZipFile(stream) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_OFFICE_EXPANDED_BYTES:
            raise ImportFailure('office_too_large', 'Office 文档解包后超过 128 MiB，请拆分后上传。')
    stream.seek(0)
    return stream


def _xlsx_blocks(raw: bytes) -> Iterator[Block]:
    from openpyxl import load_workbook

    workbook = load_workbook(_office_container(raw), read_only=True, data_only=True, keep_links=False)
    try:
        for sheet in workbook.worksheets:
            if sheet.max_column is not None and sheet.max_column > MAX_SHEET_COLUMNS:
                raise ImportFailure('too_many_columns', f'{sheet.title} 最多支持 {MAX_SHEET_COLUMNS} 列。')
            yield from _sheet_blocks(enumerate(
                (tuple(_excel_value(cell) for cell in row) for row in sheet.iter_rows()), 1), sheet.title)
    finally:
        workbook.close()


def _excel_value(cell):
    value = cell.value
    if type(value) is int and value >= 0 and re.fullmatch(r'0{2,}', cell.number_format or ''):
        return str(value).zfill(len(cell.number_format))
    return value


def _docx_blocks(raw: bytes) -> Iterator[Block]:
    from docx import Document
    from docx.text.paragraph import Paragraph

    document = Document(_office_container(raw))
    headings: list[tuple[int, str]] = []
    table_index = 0
    for item in document.iter_inner_content():
        path = [title for _, title in headings]
        if isinstance(item, Paragraph):
            paragraph = item.text.strip()
            if not paragraph:
                continue
            match = re.fullmatch(r'Heading\s*([1-6])', item.style.style_id, re.I)
            if match:
                level = int(match[1])
                headings = [(depth, title) for depth, title in headings if depth < level]
                headings.append((level, paragraph))
            else:
                yield Block(paragraph, path, {'location_kind': 'section'})
        else:
            table_index += 1
            rows = (tuple(cell.text for cell in row.cells) for row in item.rows)
            for row, text in _table_records(enumerate(rows, 1)):
                yield Block(text, [*path, f'表格 {table_index}', f'第 {row} 行'], {
                    'location_kind': 'row', 'row_number': row, 'record_id': f'table-{table_index}:{row}',
                })


def _vision_records(raw: bytes, media_type: str, vision) -> Iterator[str]:
    fields: list[str] = []
    seen: set[str] = set()
    for line in vision(raw, media_type).splitlines():
        match = re.fullmatch(r'\s*[-*]\s+\*\*([^*]+)\*\*\s*[:：]?\s*(.+?)\s*', line)
        if not match or not any(char.isalnum() for char in match[2]):
            continue
        label, unit = _header(match[1])
        if label in seen and label in ('卡号', '面料名称', '行号', '记录'):
            yield '\n'.join(fields)
            fields, seen = [], set()
        fields.append(f'- **{label}** {_with_unit(match[2], unit)}')
        seen.add(label)
    if fields:
        yield '\n'.join(fields)


def _render_pdf_page(raw: bytes, page_index: int) -> bytes:
    from pypdfium2 import PdfDocument

    with PDFIUM_LOCK, PdfDocument(raw) as document:
        page = document[page_index]
        bitmap = page.render(scale=min(2.5, 2560 / max(page.get_size())))
        try:
            with BytesIO() as output, bitmap.to_pil() as image:
                image.save(output, 'PNG')
                return output.getvalue()
        finally:
            bitmap.close()


def _pdf_blocks(raw: bytes, vision, warnings: list[str]) -> Iterator[Block]:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    reader = PdfReader(BytesIO(raw))
    if reader.is_encrypted:
        raise ImportFailure('encrypted_pdf', 'PDF 已加密，请解除密码后上传。')
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ImportFailure('too_many_pages', f'PDF 最多支持 {MAX_PDF_PAGES} 页，请拆分后上传。')
    scans = 0
    for number, page in enumerate(reader.pages, 1):
        headings = [f'第 {number} 页']
        location = {'location_kind': 'page', 'page_number': number}
        try:
            text = page.extract_text().strip()
        except (PdfReadError, ValueError):
            text = ''
        if sum(char.isalnum() for char in text) >= 20:
            yield Block(text, headings, location)
            continue
        try:
            if scans >= MAX_SCAN_PAGES:
                raise ImportFailure('scan_limit', f'每份 PDF 最多识别 {MAX_SCAN_PAGES} 个扫描页。')
            if isinstance(vision, VisionReader):
                vision.configuration()
            scans += 1
            records = list(_vision_records(_render_pdf_page(raw, number - 1), 'image/png', vision))
            if not records:
                raise ImportFailure('vision_no_content', '视觉识别没有提取到可辨认的文字。')
            for index, record in enumerate(records, 1):
                yield Block(record, headings, {**location, 'record_id': f'page-{number}:{index}', 'extraction': 'vision'})
        except (ImportFailure, RuntimeError, OSError, ValueError) as exc:
            message = str(exc) if isinstance(exc, ImportFailure) else '扫描页无法渲染。'
            warnings.append(f'{headings[0]}：{message}')


def _pieces(text: str) -> Iterator[str]:
    text = text.strip()
    if len(text) <= MAX_CHARS:
        if text:
            yield text
        return
    # Repeat short identifying fields so each portion of a wide row remains attributable.
    anchors = [line for line in text.splitlines()
               if len(line) <= 100 and line.startswith(('- **卡号** ', '- **面料名称** '))]
    anchor = '\n'.join(dict.fromkeys(anchors))[:200]
    prefix = f'{anchor}\n' if anchor else ''
    limit = MAX_CHARS - len(prefix)
    consumed = False
    while text:
        cut = min(len(text), limit if consumed else MAX_CHARS)
        if cut < len(text):
            boundary = text.rfind('\n', 0, cut)
            if boundary > 0:
                cut = boundary
        piece = text[:cut].strip()
        if piece:
            yield (prefix if consumed and prefix not in piece else '') + piece
            consumed = True
        text = text[cut:].lstrip()


def parse_structured_document(filename: str, raw: bytes, suffix: str, *, vision=None) -> dict:
    from pypdf.errors import PdfReadError

    vision = vision if vision is not None else VisionReader()
    warnings: list[str] = []
    metadata = {}
    document_id = digest(filename.encode('utf-8') + b'\0' + raw)
    chunks = []
    text_parts = []
    offset, line = 0, 1
    try:
        if suffix in IMAGE_TYPES:
            media_type = IMAGE_TYPES[suffix]
            with open_image(raw, media_type):
                pass
            metadata = {'media_type': media_type, 'asset_filename': filename}
            blocks = (Block(record, [], {**metadata, 'location_kind': 'image', 'record_id': f'image:{index}',
                                        'extraction': 'vision'})
                      for index, record in enumerate(_vision_records(raw, media_type, vision), 1))
        elif suffix == '.pdf':
            blocks = _pdf_blocks(raw, vision, warnings)
        else:
            parser = {'.csv': _csv_blocks, '.xlsx': _xlsx_blocks, '.docx': _docx_blocks, '.json': _json_blocks}[suffix]
            blocks = parser(raw)
        for block in blocks:
            for part in _pieces(block.text):
                chunk_id = digest(f'{document_id}:{len(chunks)}:multi-format-v1'.encode())
                lines = part.count('\n')
                chunks.append({
                    'document_id': document_id, 'chunk_id': chunk_id, 'filename': filename,
                    'source_title': filename, 'heading_path': block.headings, **block.location,
                    'text': part, 'char_start': offset, 'char_end': offset + len(part),
                    'line_start': line, 'line_end': line + lines,
                })
                if len(chunks) > MAX_CHUNKS:
                    raise ImportFailure('too_many_chunks', '片段数不能超过 20,000。')
                text_parts.append(part)
                offset += len(part) + 2
                line += lines + 2
    except ImportFailure as exc:
        raise ImportFailure(exc.code, f'{filename}：{exc}') from exc
    except UnicodeDecodeError as exc:
        msg = 'JSON 请使用 UTF-8 编码。' if suffix == '.json' else 'CSV 请使用 UTF-8 或 GB18030 编码。'
        raise ImportFailure('invalid_encoding', f'{filename}：{msg}') from exc
    except (BadZipFile, PdfReadError, csv.Error, ValueError, OSError, KeyError, RuntimeError, SyntaxError) as exc:
        raise ImportFailure('invalid_document', f'{filename}：文件损坏或格式无法解析。') from exc
    if not chunks:
        reason = warnings[0] if warnings else '没有可检索的正文。'
        raise ImportFailure('no_content', f'{filename}：{reason}')
    return {'document_id': document_id, 'filename': filename, 'sha256': digest(raw), 'size_bytes': len(raw),
            'text': '\n\n'.join(text_parts), 'chunks': chunks, **metadata, **({'warnings': warnings} if warnings else {})}
