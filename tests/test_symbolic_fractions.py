"""Source geometry, precedence, refusal and tampering regressions for formulas."""
from collections import Counter
import copy
import json
import os
from pathlib import Path

from bs4 import BeautifulSoup
import pymupdf
import pytest

from document_converter.converter import convert_document
from document_converter.fidelity import Inspector, canonical
from document_converter.fraction_layout import cell_layout, detect_fractions
from document_converter.math_witness import read_cell, verify_fraction
from document_converter.pdf_tables import characters, editable_table, extract_tables


def draw_fraction(page, a='x', b='2', *, x=90, y=72, bar=True):
    font = pymupdf.Font('helv')
    width = max(font.text_length(a, fontsize=8), font.text_length(b, fontsize=8))
    for value, baseline in ((a,y-5.5), (b,y+5.5)):
        offset = (width-font.text_length(value, fontsize=8))/2
        page.insert_text((x+offset,baseline),value,fontsize=8)
    if bar:
        page.draw_line((x-2,y-2.4),(x+width+2,y-2.4),width=.3)


def render_cell(layout):
    return BeautifulSoup(editable_table({'rows':1,'columns':1,'geometry_gaps':0,
        'cells':[{'row':0,'column':0,'rowspan':1,'colspan':1,**layout}]}),'html.parser').td


@pytest.mark.parametrize(('a','b','expected'),[
    ('x','2','(x/2)'), ('3','y','(3/y)'), ('a','b','(a/b)'),
    ('D-d','2L','((D-d)/(2L))'), ('x+y','a-b','((x+y)/(a-b))'),
    ('(x+y)','z','(((x+y))/z)'), ('a','-2','(a/-2)'),
])
def test_symbolic_operands_preserve_source_and_precedence(a,b,expected):
    with pymupdf.open() as doc:
        page=doc.new_page(); draw_fraction(page,a,b)
        chars=characters(page); drawings=page.get_drawings()
        layout=cell_layout(chars,drawings)
        assert layout['text']==expected
        assert layout['fractions'][0]['kind']=='symbolic_fraction'
        assert Counter(canonical(layout['source_text']))==Counter(canonical(a+b))
        assert verify_fraction(layout['fractions'][0],chars,drawings,set()) is None
        node=render_cell(layout)
        assert node.select_one('.symbolic-fraction')
        accounting,display,claims,errors=read_cell(node)
        assert not errors and accounting==a+b and display==expected
        assert verify_fraction(claims[0],chars,drawings,set()) is None


@pytest.mark.parametrize('mutation',['missing_bar','grid','fragmented_grid','partial_symbol','extra_stacked'])
def test_geometric_guards_apply_to_symbols(mutation):
    with pymupdf.open() as doc:
        p=doc.new_page(); draw_fraction(p,bar=mutation!='missing_bar')
        if mutation=='grid':
            p.draw_line((88,55),(88,87))
        if mutation=='fragmented_grid':
            p.draw_line((60,69.6),(88,69.6)); p.draw_line((96.448,69.6),(130,69.6))
        if mutation=='partial_symbol':
            p.insert_text((85.6,66.5),'a',fontsize=8)
        if mutation=='extra_stacked':
            p.insert_text((91,71),'j',fontsize=5)
        assert not detect_fractions(characters(p),p.get_drawings())


def test_inline_function_coefficient_does_not_become_mixed_integer():
    with pymupdf.open() as doc:
        p=doc.new_page(); draw_fraction(p)
        p.insert_text((48,72),'C = 2tan',fontsize=8)
        layout=cell_layout(characters(p),p.get_drawings())
        assert ''.join(layout['text'].split())=='C=2tan(x/2)'
        assert 'whole' not in layout['fractions'][0]


@pytest.mark.parametrize(('a','b'),[('x+','2'),('x','0'),('x','(a'),('=','2')])
def test_unsupported_syntax_is_retained_and_flagged(a,b):
    with pymupdf.open() as doc:
        p=doc.new_page(); draw_fraction(p,a,b)
        layout=cell_layout(characters(p),p.get_drawings())
        assert not layout.get('fractions')
        assert layout['fraction_reviews']
        assert Counter(canonical(layout.get('source_text',layout['text'])))==Counter(canonical(a+b))


@pytest.mark.parametrize('mutation',['bar','symbol','swapped','reuse'])
def test_independent_symbolic_witness_rejects_forged_claim(mutation):
    with pymupdf.open() as doc:
        p=doc.new_page(); draw_fraction(p)
        chars=characters(p); drawings=p.get_drawings()
        f=copy.deepcopy(detect_fractions(chars,drawings)[0]); used=set()
        if mutation=='bar':
            f['bar'][1]+=1; f['bar'][3]+=1
        if mutation=='symbol':
            f['numerator']='y'
        if mutation=='swapped':
            f['numerator'],f['denominator']=f['denominator'],f['numerator']
            f['numerator_bbox'],f['denominator_bbox']=f['denominator_bbox'],f['numerator_bbox']
        if mutation=='reuse':
            used.update(f['character_ids'])
        assert verify_fraction(f,chars,drawings,used) is not None


def test_compound_ratio_punctuation_is_verified_not_silently_discarded():
    with pymupdf.open() as doc:
        p=doc.new_page(); draw_fraction(p,'x+y','a-b')
        node=render_cell(cell_layout(characters(p),p.get_drawings()))
        node.select('.math-generated')[1].string='/'  # Drops grouping around the operands.
        _,_,claims,errors=read_cell(node)
        assert errors and not claims


def test_full_conversion_inspection_and_repair_from_source(tmp_path):
    source=tmp_path/'symbolic.pdf'; md=tmp_path/'symbolic.md'
    with pymupdf.open() as doc:
        p=doc.new_page(width=240,height=140)
        for y in (20,40,110): p.draw_line((20,y),(220,y))
        for x in (20,70,220): p.draw_line((x,20),(x,110))
        p.insert_text((25,33),'Name',fontsize=8);p.insert_text((80,33),'Formula',fontsize=8)
        p.insert_text((25,72),'ratio',fontsize=8);draw_fraction(p,'x+y','a-b',x=150)
        doc.save(source)
    convert_document(source,md)
    result=Inspector(source,md,tmp_path/'check').run(ocr='none')
    assert result['fraction_checks']==1
    assert result['derived_fraction_syntax_characters']==7
    assert not result['severity_counts'].get('error')
    audit=json.loads(md.with_suffix('.audit.json').read_text(encoding='utf-8'))
    assert audit['fraction_reconstruction']['symbolic_fractions']==1
    assert audit['fraction_reconstruction']['numeric_fractions']==0
    # Build a historical plain-text representation and remove recorded atoms.
    soup=BeautifulSoup(md.read_text(encoding='utf-8'),'html.parser')
    soup.select_one('.symbolic-fraction').replace_with('x+y\na-b')
    md.write_text(str(soup),encoding='utf-8')
    structure=tmp_path/'symbolic_assets/structure.jsonl'
    records=[json.loads(line) for line in structure.read_text(encoding='utf-8').splitlines()]
    for t in records[0]['tables']:
        for cell in t['cells']:
            if cell.get('fractions'):
                cell['text']='x+y\na-b'
                for key in ('fractions','math_parts','source_text','linear_text'): cell.pop(key,None)
    structure.write_text(''.join(json.dumps(r)+'\n' for r in records),encoding='utf-8')
    checker=Inspector(source,md,tmp_path/'unencoded')
    checker.run(ocr='none',verify_images=False)
    assert any(f['kind']=='fraction_encoding_review' for f in checker.findings)
    from document_converter.table_refresh import refresh_table_text
    repair=refresh_table_text(source,md,pages=[1],recheck_fraction_grid=True)
    assert repair['changed_cells']==1
    result=Inspector(source,md,tmp_path/'repaired').run(ocr='none')
    assert result['fraction_checks']==1 and not result['severity_counts'].get('error')


def test_page_scoped_refresh_keeps_other_pages_and_structure_unchanged(tmp_path):
    source=tmp_path/'two.pdf'; md=tmp_path/'two.md'
    with pymupdf.open() as doc:
        for i in range(2):
            p=doc.new_page(width=240,height=140)
            for y in (20,40,110): p.draw_line((20,y),(220,y))
            for x in (20,70,220): p.draw_line((x,20),(x,110))
            p.insert_text((25,33),'Name',fontsize=8);p.insert_text((80,33),'Formula',fontsize=8)
            p.insert_text((25,72),'ratio',fontsize=8);draw_fraction(p,'x','2',x=150)
        doc.save(source)
    convert_document(source,md)
    original=md.read_text(encoding='utf-8')
    structure=tmp_path/'two_assets/structure.jsonl'
    before=[json.loads(l) for l in structure.read_text(encoding='utf-8').splitlines()]
    from document_converter.table_refresh import refresh_table_text
    result=refresh_table_text(source,md,pages=[1],recheck_fraction_grid=True)
    after=[json.loads(l) for l in structure.read_text(encoding='utf-8').splitlines()]
    assert result['refreshed_tables']==1
    assert before[1]==after[1]
    boundary='<!-- PDF_PAGE:2 -->'
    assert original.split(boundary)[1]==md.read_text(encoding='utf-8').split(boundary)[1]
    for invalid in ([],[0],[3],[True]):
        with pytest.raises(ValueError): refresh_table_text(source,md,pages=invalid)


@pytest.mark.private_source
def test_original_wedge_ratio_is_one_inline_fraction_with_three_columns(tmp_path):
    source=os.environ.get('HANDBOOK_PDF')
    if not source:
        source=next((Path(__file__).resolve().parents[1]/'origin').glob('实用机械加工工艺手册 第5版*.pdf'),None)
    if not source: pytest.skip('Original handbook not installed')
    with pymupdf.open(source) as doc:
        p=doc[407]; chars=characters(p); drawings=p.get_drawings()
        tables,issues=extract_tables(p,chars,tmp_path,'assets',408)
        assert not issues
        table=next(t for t in tables if t['id']=='p00408-t01')
        assert (table['rows'],table['columns'])==(6,3)
        cell=next(c for c in table['cells'] if (c['row'],c['column'])==(4,2))
        assert ''.join(cell['linear_text'].split())=='楔体角的半角正切值的2倍，即C=2tan(β/2)'
        f=cell['fractions'][0]
        assert (f['numerator'],f['denominator'])==('β','2')
        assert verify_fraction(f,chars,drawings,set()) is None
