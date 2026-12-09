import json

import pymupdf
import pytest

from document_converter.converter import convert_document
from document_converter.fidelity import fingerprint, parse_markdown
from document_converter.table_evidence import render_table_block, strip_legacy_table_notices
from document_converter.table_refresh import refresh_table_text


def test_partial_conversion_keeps_printed_label_and_blocks_annotated_cell(tmp_path):
    pdf, output = tmp_path / 'test.pdf', tmp_path / 'pilot.md'
    with pymupdf.open() as doc:
        for number in range(398, 401):
            page = doc.new_page(width=400, height=500)
            for i, digit in reversed(list(enumerate(str(number)))):
                page.insert_text((340 + 6 * i, 29), digit, fontsize=10)
            page.insert_text((130, 29), 'Machining handbook')
            page.insert_text((40, 57), 'Page content begins here.')
            for y in (85, 110, 135):
                page.draw_line((40, y), (360, y))
            for x in (40, 200, 360):
                page.draw_line((x, 85), (x, 135))
            for x, y, content in [(55, 101, 'Material'), (220, 101, 'Hardness HBW'),
                                  (55, 126, 'Sample'), (220, 126, '63')]:
                page.insert_text((x, y), content)
        doc.save(pdf)
    review = tmp_path / 'review.json'
    record = {'version': 1, 'source_sha256': fingerprint(pdf), 'tables': [
        {'pdf_page': 2, 'table_id': 'p00002-t01', 'bbox': [40, 85, 360, 135], 'issues': [
            {'code': 'printed_unit_uncertain', 'note': 'Check against the print.',
             'witnesses': [{'row': 1, 'column': 1, 'span': [1, 1], 'text': '63'}]}]}]}
    review.write_text(json.dumps(record), encoding='utf-8')
    convert_document(pdf, output, pages='2', table_review=review)
    md = output.read_text(encoding='utf-8')
    assert 'P399' in md.splitlines()
    assert not any(line.strip() == '3 9 9' for line in md.splitlines())
    assert parse_markdown(md)[1] == [2]
    assert 'data-extraction="review_required"' in md
    assert 'data-review="printed_unit_uncertain">63</td>' in md
    assert '表格需复核' not in md
    assert 'Check against the print.' not in md
    data = json.loads((tmp_path / 'pilot_assets' / 'structure.jsonl').read_text(encoding='utf-8'))
    assert data['printed_page_source']['text'] == '399'
    assert data['tables'][0]['evidence']['annotations'][0]['evidence_refs'] == ['p00002-t01-r002-c002']
    assert data['tables'][0]['evidence']['annotations'][0]['note'] == 'Check against the print.'
    record['tables'][0]['issues'][0]['witnesses'][0]['text'] = '64'
    review.write_text(json.dumps(record), encoding='utf-8')
    with pytest.raises(ValueError, match='单元格不一致'):
        convert_document(pdf, output, pages='2', table_review=review, overwrite=True)
    assert output.read_text(encoding='utf-8') == md

    legacy = md.replace('\n\n<table ', '\n\n> 表格需复核，暂停自动知识抽取。Check against the print.\n\n<table ', 1)
    assert legacy != md
    output.write_text(legacy, encoding='utf-8')
    refresh_table_text(pdf, output, pages=[2])
    assert output.read_text(encoding='utf-8') == md
    assert json.loads(output.with_suffix('.audit.json').read_bytes())['markdown_sha256'] == fingerprint(output)


@pytest.mark.parametrize('legacy_label', ['网格待复核', '网格不确定，未推断行列'])
def test_legacy_cleanup_keeps_source_text_and_metadata(legacy_label):
    source = '> 表格需复核，暂停自动知识抽取。原文引语'
    label = f'<summary>展开保留的原表文字（{legacy_label}）</summary>'
    wrapper = '<!-- TABLE:p00002-t01 -->\r\n![完整表格 · PDF 第 2 页](table.png)\r\n\r\n<details>\r\n'
    box = ('<div data-evidence-id="p00002-t01" data-extraction="review_required" '
           'data-logical-table-id="p00001-t01" data-continues="p00001-t01"></div>')
    content = '<table><tr><td data-review="original">表格需复核。</td></tr></table>'
    existing = '\r\n\r\n'.join([source, label, wrapper + label, box,
                                '> 表格需复核，暂停自动知识抽取。附加标注', content, '</details>'])
    expected = '\r\n\r\n'.join([source, label, wrapper + '<summary>展开原表文字</summary>', box, content, '</details>'])
    assert strip_legacy_table_notices(existing) == expected
    assert strip_legacy_table_notices(expected) == expected


def test_fallback_table_has_neutral_label():
    block = render_table_block({'id': 'p00002-t01', 'image': 'table.png', 'fallback': True,
                                'evidence': {'extraction': 'review_required', 'review_codes': ['no_grid']}},
                               2, '<pre>原表文字</pre>')
    assert '<summary>展开原表文字</summary>' in block
    assert '<pre>原表文字</pre>' in block
    assert 'data-extraction="review_required"' in block
    assert '复核' not in block
