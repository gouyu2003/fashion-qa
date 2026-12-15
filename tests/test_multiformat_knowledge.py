from io import BytesIO
from base64 import b64decode

import httpx
import pytest
from docx import Document
from openpyxl import Workbook
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from src.knowledge.corpus import ImportFailure, MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES, parse_document
from src.knowledge.store import KnowledgeStore, retriever_from_corpus_snapshot
from src.knowledge.vision import VisionReader


def save_to_bytes(file):
    stream = BytesIO()
    file.save(stream)
    return stream.getvalue()


def image_bytes(format='PNG'):
    with Image.new('RGB', (600, 400), '#767952') as image:
        stream = BytesIO()
        image.save(stream, format)
        return stream.getvalue()


def pdf_bytes(*, text=True, scan=True):
    writer = PdfWriter()
    if text:
        page = writer.add_blank_page(240, 180)
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): DictionaryObject({
                NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                NameObject('/BaseFont'): NameObject('/Helvetica'),
            })}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b'BT /F1 10 Tf 20 90 Td (Fabric AB123 has a linen blend and dry cleaning instructions.) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
    if scan:
        writer.append(BytesIO(image_bytes('PDF')))
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_xlsx_header_record_location_and_missing_formula_cache(tmp_path):
    book = Workbook()
    sheet = book.active
    sheet.title = '面料规格'
    sheet.merge_cells('A1:E1')
    sheet['A1'] = '供应商报价单'
    sheet.append(['基础信息', None, None, '规格', None])
    sheet.append(['货号', '面料名称', '色号', '克重（g/㎡）', '门幅'])
    sheet.append(['AB123', '棉麻', '墨黑', 195, '=70+70'])
    sheet.append(['AB123', '棉麻', '藏蓝', 220, 150])
    raw = save_to_bytes(book)
    doc = parse_document('规格.XLSX', raw)
    first, second = doc['chunks']
    assert first['heading_path'] == ['面料规格', '第 4 行']
    assert first['row_number'] == 4 and first['sheet_name'] == '面料规格'
    assert '- **卡号** AB123' in first['text']
    assert '- **颜色** 墨黑' in first['text']
    assert '- **克重** 195 g/㎡' in first['text']
    assert '门幅' not in first['text']
    assert second['record_id'] != first['record_id']
    assert '- **克重** 220 g/㎡' in second['text']
    assert '墨黑' not in second['text']
    store = KnowledgeStore(tmp_path)
    detail = store.import_files('local', '规格表', [('规格.XLSX', raw)])
    retrieved = retriever_from_corpus_snapshot(store.resolve('local', detail['source_id']))
    assert retrieved.search('AB123 墨黑', top_k=1)[0]['row_number'] == 4


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-8-sig', 'gb18030'])
def test_csv_reads_quoted_records_and_reports_physical_lines(encoding):
    raw = '货号,面料名称,成分\r\n"0007","真丝,哑光","桑蚕丝\n弹性纤维"\r\n0012,亚麻,亚麻\r\n'.encode(encoding)
    first, second = parse_document('规格.csv', raw)['chunks']
    assert first['heading_path'] == ['CSV', '第 2 行']
    assert second['row_number'] == 4
    assert '- **卡号** 0007' in first['text']
    assert '真丝,哑光' in first['text']


def test_docx_preserves_heading_order_and_embedded_table_rows():
    word = Document()
    word.add_heading('护理说明', 1)
    word.add_paragraph('首次洗涤请分色。')
    word.add_heading('面料参数', 2)
    table = word.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = '货号', '克重'
    table.cell(1, 0).text, table.cell(1, 1).text = 'CN-15', '175 g/m²'
    word.add_paragraph('避开阳光直接曝晒。')
    first, second, third = parse_document('洗护.docx', save_to_bytes(word))['chunks']
    assert first['heading_path'] == ['护理说明']
    assert second['heading_path'] == ['护理说明', '面料参数', '表格 1', '第 2 行']
    assert '- **卡号** CN-15\n- **克重** 175 g/m²' == second['text']
    assert third['text'] == '避开阳光直接曝晒。'


def test_pdf_text_and_rendered_scan_have_page_provenance():
    def vision(raw, media_type):
        assert media_type == 'image/png'
        with Image.open(BytesIO(raw)) as page:
            assert page.format == 'PNG'
            assert page.width > 1
        return '- **卡号** AB123\n- **洗护条件** 仅手洗'

    raw = pdf_bytes()
    direct, scan = parse_document('护理.pdf', raw, vision=vision)['chunks']
    assert direct['heading_path'] == ['第 1 页'] and 'linen blend' in direct['text']
    assert scan['page_number'] == 2 and scan['extraction'] == 'vision' and '仅手洗' in scan['text']
    fallback = parse_document('护理.pdf', raw)
    assert len(fallback['chunks']) == 1 and '第 2 页' in fallback['warnings'][0]
    assert '视觉解析未启用' in fallback['warnings'][0]
    with pytest.raises(ImportFailure, match='视觉解析未启用'):
        parse_document('扫描.pdf', pdf_bytes(text=False))


@pytest.mark.parametrize(('extension', 'encoding', 'mime'), [
    ('png', 'PNG', 'image/png'), ('jpg', 'JPEG', 'image/jpeg'),
    ('jpeg', 'JPEG', 'image/jpeg'), ('webp', 'WEBP', 'image/webp'),
])
def test_image_bytes_use_injected_vision_and_attach_asset(extension, encoding, mime):
    raw = image_bytes(encoding)

    def vision(image, media_type):
        assert image == raw and media_type == mime
        return '- **货号** FAB-57\n- **面料名称** 亚麻\n- **洗护** 仅手洗'

    filename = f'吊卡.{extension}'
    result = parse_document(filename, raw, vision=vision)
    item = result['chunks'][0]
    assert item['asset_filename'] == filename and item['media_type'] == mime
    assert item['extraction'] == 'vision' and '- **洗护条件** 仅手洗' in item['text']
    assert MAX_FILE_BYTES == 20 * 1024 * 1024
    assert MAX_TOTAL_BYTES == 100 * 1024 * 1024
    assert MAX_FILES == 50


def test_vision_uses_opt_in_compatible_request_without_network(monkeypatch):
    monkeypatch.setenv('MAQA_VISION_DISABLED', '0')
    monkeypatch.setenv('MAQA_DISABLE_MODEL_CALLS', '0')
    monkeypatch.delenv('MAQA_VISION_MODEL', raising=False)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'offline-fake')
    monkeypatch.setenv('DEEPSEEK_BASE_URL', 'https://dashscope.aliyuncs.com/compatible-mode/v1')

    def post(url, *, json, headers, timeout):
        assert url.endswith('/compatible-mode/v1/chat/completions')
        assert headers['Authorization'] == 'Bearer offline-fake'
        assert json['model'] == 'qwen3.7-plus'
        content = json['messages'][0]['content']
        assert content[0]['type'] == 'text' and content[1]['type'] == 'image_url'
        payload = content[1]['image_url']['url']
        assert payload.startswith('data:image/jpeg;base64,')
        with Image.open(BytesIO(b64decode(payload.split(',', 1)[1]))) as image:
            assert image.format == 'JPEG'
        return httpx.Response(200, request=httpx.Request('POST', url),
                              json={'choices': [{'message': {'content': '- **克重(g/㎡)** 195'}}]})

    monkeypatch.setattr('src.knowledge.vision.httpx.post', post)
    doc = parse_document('吊卡.png', image_bytes(), vision=VisionReader())
    assert doc['chunks'][0]['text'] == '- **克重** 195 g/㎡'


def test_json_records_parse_and_filter_placeholders(tmp_path):
    import json
    raw = json.dumps([
        {
            '卡号': 'M1PC2411444ZR-2',
            '面料名称': '印花植绒',
            '成分': '100%锦纶',
            '克重': '85GSM',
            '门幅': '145CM',
            '面料分类': '面料-梭织类-染色类-全化纤型',
            '工艺': '染色',
            '密度与织法': '-',
            '参考单价': '18.0 元/米',
            '规格': '',
            'note': None,
        },
        {
            '卡号': 'MTXD1903597',
            '面料名称': '-',
            '成分': 'N/A',
        },
    ], ensure_ascii=False).encode('utf-8')
    doc = parse_document('fabtank.json', raw)
    assert len(doc['chunks']) == 2
    first, second = doc['chunks']
    assert first['heading_path'] == ['JSON', '第 1 条']
    assert first['location_kind'] == 'row' and first['record_id'] == 'json:1'
    assert '- **卡号** M1PC2411444ZR-2' in first['text']
    assert '- **参考单价** 18.0 元/米' in first['text']
    assert '密度与织法' not in first['text'] and '规格' not in first['text']
    assert second['text'] == '- **卡号** MTXD1903597'

    wrapped = json.dumps({'records': [{'货号': 'AB1', '面料名称': '亚麻'}]}, ensure_ascii=False).encode('utf-8')
    assert '- **卡号** AB1' in parse_document('wrapped.json', wrapped)['chunks'][0]['text']

    with pytest.raises(ImportFailure, match='JSON 语法无效'):
        parse_document('bad.json', b'{bad')
    with pytest.raises(ImportFailure, match='没有可检索的记录'):
        parse_document('empty.json', b'[]')

    store = KnowledgeStore(tmp_path)
    detail = store.import_files('local', 'JSON面料库', [('fabtank.json', raw)])
    retrieved = retriever_from_corpus_snapshot(store.resolve('local', detail['source_id']))
    assert retrieved.search('印花植绒 锦纶', top_k=1)[0]['record_id'] == 'json:1'


def test_table_skips_dash_placeholders():
    book = Workbook()
    sheet = book.active
    sheet.append(['卡号', '面料名称', '成分', '密度与织法'])
    sheet.append(['M1C01', '棉弹贡缎', '97%棉 3%氨纶', '-'])
    chunk = parse_document('clean.xlsx', save_to_bytes(book))['chunks'][0]
    assert '密度与织法' not in chunk['text']
    assert '- **卡号** M1C01' in chunk['text']


def test_batch_links_records_to_swatch_images_without_vision(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv('MAQA_VISION_DISABLED', '1')
    records = json.dumps([
        {'卡号': 'M1PC2411444ZR-2', '面料名称': '印花植绒', '成分': '100%锦纶'},
        {'卡号': 'AB1', '面料名称': '亚麻布', '成分': '100%亚麻'},
        {'卡号': 'M2X', '面料名称': '提花', '图片': 'custom-swatch.png'},
    ], ensure_ascii=False).encode('utf-8')
    jpg_a = image_bytes('JPEG')
    jpg_b = image_bytes('JPEG')
    png_c = image_bytes('PNG')

    store = KnowledgeStore(tmp_path)
    detail = store.import_files('local', '图文面料库', [
        ('fabtank.json', records),
        ('M1PC2411444ZR-2_印花植绒.jpg', jpg_a),
        ('AB12_干扰图.jpg', jpg_b),
        ('custom-swatch.png', png_c),
    ])
    # AB12_干扰图.jpg does not match AB1 and fails because vision is disabled.
    assert detail['status'] == 'failed'
    assert detail['versions'][0]['error']['code'] == 'vision_disabled'

    ready = store.import_files('local', '图文面料库', [
        ('fabtank.json', records),
        ('M1PC2411444ZR-2_印花植绒.jpg', jpg_a),
        ('custom-swatch.png', png_c),
    ])
    assert ready['status'] == 'ready'
    source_id = ready['source_id']
    chunks = store.chunks('local', source_id, 1, 10, 0)['items']
    by_record = {c['record_id']: c for c in chunks}
    assert by_record['json:1']['asset_filename'] == 'M1PC2411444ZR-2_印花植绒.jpg'
    assert by_record['json:1']['media_type'] == 'image/jpeg'
    assert 'asset_filename' not in by_record['json:2']
    assert by_record['json:3']['asset_filename'] == 'custom-swatch.png'
    assert by_record['json:3']['media_type'] == 'image/png'
    asset_path, mime = store.image_asset('local', source_id, 1, 'M1PC2411444ZR-2_印花植绒.jpg')
    assert mime == 'image/jpeg' and asset_path.read_bytes() == jpg_a
    thumb_path, thumb_mime = store.image_asset('local', source_id, 1, 'M1PC2411444ZR-2_印花植绒.jpg', thumbnail=True)
    assert thumb_mime == 'image/png' and thumb_path.is_file()
