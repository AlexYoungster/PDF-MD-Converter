import json
import os
from pathlib import Path

import pymupdf
import pytest

from document_converter.compound_math import compound_records
from document_converter.converter import convert_document
from document_converter.fidelity import Inspector
from document_converter.fraction_layout import cell_layout, detect_fractions
from document_converter.pdf_tables import characters, extract_tables
from document_converter.table_refresh import refresh_table_text


def test_body_fraction_is_atomic_and_independently_checked(tmp_path):
    pdf = tmp_path / 'formula.pdf'
    markdown = tmp_path / 'formula.md'
    with pymupdf.open() as document:
        page = document.new_page(width=360, height=420)
        page.insert_text((65, 120), 'P =', fontsize=8)
        page.insert_text((81, 114.5), '25.4', fontsize=8)
        page.draw_line((80, 117.6), (98, 117.6), width=.3)
        page.insert_text((87, 125.5), 'n', fontsize=8)
        document.save(pdf)
    convert_document(pdf, markdown)
    text = markdown.read_text(encoding='utf-8')
    assert '(25.4/n)</span>' in text
    assert '<!-- TABLE:' not in text
    assert '\n\nn\n\n' not in text
    metadata = json.loads((tmp_path / 'formula_assets/structure.jsonl').read_text(encoding='utf-8'))
    witness, = metadata['body_expressions']
    assert witness['kind'] == 'vector_fraction'
    audit = Inspector(pdf, markdown, tmp_path / 'audit')
    assert not audit.run(ocr='none')['severity_counts'].get('error')
    markdown.write_text(text.replace('(25.4/n)</span>', '(25.4/m)</span>'), encoding='utf-8')
    audit = Inspector(pdf, markdown, tmp_path / 'tampered')
    audit.run(ocr='none')
    assert any(item['kind'] == 'expression_evidence_difference' for item in audit.findings)


def test_fraction_gate_preserves_existing_scope_and_rejects_nested_denominator():
    with pymupdf.open() as doc:
        page = doc.new_page(width=220, height=220)
        page.insert_text((65, 43), '90°', fontsize=8)
        page.draw_line((64, 47), (80, 47), width=.35)
        page.insert_text((70, 55), 'z', fontsize=8)
        page.insert_text((129, 102), 'p', fontsize=8)
        page.draw_line((115, 107), (149, 107), width=.35)
        page.insert_text((125, 114), '180°', fontsize=8)
        page.draw_line((125, 119), (146, 119), width=.35)
        page.insert_text((133, 126), 'z', fontsize=8)
        page.insert_text((44, 163), '25.4', fontsize=8)
        page.draw_line((43, 167), (61, 167), width=.35)
        page.insert_text((50, 175), 'n', fontsize=8)
        fractions = detect_fractions(characters(page), page.get_drawings())
    operands = [(f['numerator'], f['denominator']) for f in fractions]
    assert operands == [('25.4', 'n')]


def test_compound_equation_rejects_an_incomplete_same_line_operator():
    with pymupdf.open() as doc:
        page = doc.new_page(width=180, height=120)
        page.insert_text((30, 71), 'a=120°-', fontsize=8)
        page.insert_text((62, 65), '90°', fontsize=8)
        page.insert_text((67, 77), 'z', fontsize=8)
        page.draw_line((61, 68.6), (77, 68.6), width=.3)
        bbox = [20, 55, 120, 80]
        draw = page.get_drawings()
        result, = compound_records(characters(page), draw, bbox)
        assert result['rendered'] == 'a=120°-((90°)/(z))'
        page.insert_text((80, 71), '+', fontsize=8)
        assert compound_records(characters(page), draw, bbox) == []


def test_handbook_compound_equations_replay_nested_division_and_wrap(tmp_path):
    if not (path := os.environ.get('HANDBOOK_PDF')) or not Path(path).is_file():
        pytest.skip('requires the original handbook via HANDBOOK_PDF')
    source = Path(path)
    markdown = tmp_path / 'handbook.md'
    convert_document(source, markdown, pages='246,369,1818,1890')
    structures = tmp_path / 'handbook_assets/structure.jsonl'
    rows = list(map(json.loads, structures.read_text(encoding='utf-8').splitlines()))
    cells = {c.get('evidence_id'): c for p in rows for t in p['tables'] for c in t['cells']}
    nested, = cells['p00369-t01-r002-c003']['expressions']
    outer, = nested['fractions']
    assert outer['denominator'] == 'sin(((180°)/(z)))'
    inner, = outer['children']
    assert (inner['numerator'], inner['denominator']) == ('180°', 'z')
    example, = cells['p01890-t02-r003-c004']['expressions']
    assert '(158.699-25.4)^{2}/(8×25.4)' in example['rendered']
    assert '((1/4)～(1/3))L' in ' '.join(b['text'] for b in rows[2]['body_expression_blocks'])
    assert sum(r['rendered'] == '(25.4/n)' for r in rows[0]['body_expressions']) == 2
    inspector = Inspector(source, markdown, tmp_path / 'checked')
    assert not inspector.run(ocr='none', verify_images=False)['severity_counts'].get('error')

    # A changed tree must fail even when the human-facing text was left intact.
    inner['denominator_ids'] = outer['numerator_ids']
    structures.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows), encoding='utf-8')
    inspector = Inspector(source, markdown, tmp_path / 'changed')
    inspector.run(ocr='none', verify_images=False)
    assert any(item['kind'] == 'expression_evidence_difference' and item['pdf_page'] == 369
               for item in inspector.findings)


def test_open_sided_grid_uses_internal_dividers_and_preserves_columns(tmp_path):
    with pymupdf.open() as doc:
        page = doc.new_page(width=320, height=240)
        for y, weight in [(30, .8), (55, .35), (80, .35), (105, .35)]:
            page.draw_line((30, y), (290, y), width=weight)
        for x in (105, 195):
            page.draw_line((x, 30), (x, 105), width=.35)
        for i, y in enumerate((45, 70, 95)):
            for x, name in zip((36, 111, 201), ('Diameter', 'Pitch', 'Grade')):
                page.insert_text((x, y), f'{name} {i}', fontsize=8)
        tables, _ = extract_tables(page, characters(page), tmp_path, 'assets', 1)
    table, = tables
    assert table['grid_origin'] == 'open_sides_from_original_horizontal_endpoints'
    assert (table['rows'], table['columns']) == (3, 3)
    assert {(c['row'], c['column']): c['text'] for c in table['cells']}[2, 1] == 'Pitch 2'


def test_tolerance_pair_binds_to_nominal_and_does_not_modify_other_dimensions():
    with pymupdf.open() as doc:
        page = doc.new_page(width=220, height=150)
        page.insert_text((20, 60), '14', fontsize=10)
        page.insert_text((32, 55.5), '+0.11', fontsize=6.5)
        page.insert_text((33, 62.5), '0', fontsize=6.5)
        page.insert_text((49, 60), 'mm; C1', fontsize=10)
        result = cell_layout(characters(page), page.get_drawings())
    assert result['linear_text'].replace(' ', '') == '14^{+0.11}_{0}mm;C1'
    assert [s['role'] for s in result['scripts']] == ['sup', 'sub']
    assert all(s['base'] == '14' for s in result['scripts'])


def test_refresh_preserves_manually_reviewed_page(tmp_path):
    pdf, markdown = tmp_path / 'source.pdf', tmp_path / 'formula.md'
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 80), 'A verified local reading.')
        doc.save(pdf)
    convert_document(pdf, markdown)
    structure = tmp_path / 'formula_assets/structure.jsonl'
    record = json.loads(structure.read_bytes())
    record['reviewed_transcriptions'] = [{'id': 'S01-1'}]
    structure.write_text(json.dumps(record), encoding='utf-8')
    files = (markdown, structure, markdown.with_suffix('.audit.json'))
    before = [path.read_bytes() for path in files]
    result = refresh_table_text(pdf, markdown, pages=[1], recheck_fraction_grid=True)
    assert result['preserved_reviewed_pages'] == [1]
    assert result['refreshed_tables'] == 0
    assert [path.read_bytes() for path in files] == before


def test_handbook_radicals_and_exponent_group_keep_existing_fraction(tmp_path):
    if not (path := os.environ.get('HANDBOOK_PDF')) or not Path(path).is_file():
        pytest.skip('requires the original handbook via HANDBOOK_PDF')
    source = Path(path)
    markdown = tmp_path / 'handbook.md'
    convert_document(source, markdown, pages='246,290-291,368,1888')
    records = {r['pdf_page']: r for r in map(json.loads, (tmp_path / 'handbook_assets/structure.jsonl')
                                            .read_text(encoding='utf-8').splitlines())}
    assert sum(r['rendered'] == '(25.4/n)' for r in records[246]['body_expressions']) == 2
    for number, count in [(290, 2), (291, 3)]:
        assert [r['rendered'] for r in records[number]['body_expressions'] if r['kind'] == 'embedded_radical'] == [
            '(√2)^(B−4)'] * count
    cells = {c.get('evidence_id'): c for p in records.values() for t in p['tables'] for c in t['cells']}
    assert '∛(d_{1})' in cells['p00368-t01-r004-c002']['linear_text']
    pyramid = cells['p01888-t01-r011-c006']
    assert '√(A_{1}A_{2})' in pyramid['linear_text']
    assert [(f['numerator'], f['denominator']) for f in pyramid['fractions']] == [('1', '3')]
    checker = Inspector(source, markdown, tmp_path / 'checked')
    assert not checker.run(ocr='none', verify_images=False)['severity_counts'].get('error')
    text = markdown.read_text(encoding='utf-8')
    markdown.write_text(text.replace('(√2)^(B−4)', '(√2)^(B+4)', 1), encoding='utf-8')
    checker = Inspector(source, markdown, tmp_path / 'changed')
    checker.run(ocr='none', verify_images=False)
    assert any(f['kind'] == 'expression_evidence_difference' for f in checker.findings)
