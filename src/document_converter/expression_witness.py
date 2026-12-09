"""Read expression annotations and check their placement against source evidence."""
import re

import pymupdf

from .expression_layout import font_fractions
from .fraction_layout import ratio_syntax
from .math_witness import verify_fraction
from .radical_layout import radical_records


def read_expressions(node):
    found = []
    for span in node.select('.source-expression'):
        found.append({'id': span.get('data-expression-id'), 'raw': span.get('data-source-text'),
                      'rendered': span.get_text(), 'figure_id': span.get('data-figure-id')})
        if span.get('data-source-text'):
            span.replace_with(span['data-source-text'])
    return found


def check_expressions(markdown, records, page, chars, drawings, *, fonts=None):
    by_id = {record['id']: record for record in records}
    errors = []
    font_evidence = None
    if any(record['kind'] == 'diagonal_fraction' for record in records):
        font_evidence = fonts if fonts is not None else font_fractions(page, chars)
    radicals = []
    if any(r['kind'] == 'embedded_radical' for r in records):
        layout_chars = [c if 'block' in c else c | {'block': c['line'][0], 'line': c['line'][1]} for c in chars]
        radicals = radical_records(page, layout_chars, drawings)
    seen = set()
    for observation in markdown:
        key = observation['id']
        evidence = by_id.get(key)
        if key in seen or not evidence or any(
                observation[k] != evidence.get(k) for k in ('raw', 'rendered', 'figure_id')):
            errors.append(f'{key}: Markdown and expression evidence differ')
            continue
        seen.add(key)
        if evidence['kind'] == 'embedded_radical':
            fields = ('ids', 'raw', 'rendered', 'radicand', 'index', 'exponent', 'geometry', 'font_sha256', 'glyph_ids')
            if not any(all(r[field] == evidence.get(field) for field in fields) for r in radicals):
                errors.append(f'{key}: radical scope, glyph or exponent differs from source')
            continue
        if evidence['kind'] in ('compound_equation', 'fraction_range_part'):
            # The owning cell or prose interval is replayed by the caller.
            continue
        numerator, denominator = evidence['numerator'], evidence['denominator']
        if evidence['kind'] == 'diagonal_fraction':
            fields = ('ids', 'raw', 'numerator', 'denominator', 'font_sha256', 'glyph_ids')
            if (observation['rendered'] != f' {numerator}/{denominator}' or not any(
                    all(f[k] == evidence[k] for k in fields) for f in font_evidence)):
                errors.append(f'{key}: embedded fraction glyphs differ')
        elif evidence['kind'] == 'vector_fraction':
            opening, separator, closing = ratio_syntax(numerator, denominator)
            issue = verify_fraction(evidence, chars, drawings, set())
            if (issue or observation['rendered'] != opening + numerator + separator + denominator + closing
                    or observation['raw'] != numerator + denominator):
                errors.append(f'{key}: {issue or "fraction notation differs"}')
            operator = pymupdf.Rect(evidence['operator_bbox'])
            if not any(c['text'] == '=' and sum(abs(a - b) for a, b in zip(operator, c['bbox'])) < .1
                       for c in chars):
                errors.append(f'{key}: equation operator missing from source')
        else:
            errors.append(f'{key}: unknown expression kind')
    if seen != by_id.keys() or len(by_id) != len(records):
        errors.append('missing or duplicated expression anchors')
    return errors
