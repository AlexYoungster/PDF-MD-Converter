"""Decode a witnessed radical and its complete group from PDF geometry."""

from hashlib import sha256
import re

from .glyph_layout import effective_em


FONT = 'O9-PK74815e4'
FONT_HASH = '79ac06e5a8a0a71ba5963a28a0de1b08393f739c8e8ecbe61a308930a96ab432'
RADICAL_GLYPH = 5019


def _box(glyphs):
    return [min(c['bbox'][0] for c in glyphs), min(c['bbox'][1] for c in glyphs),
            max(c['bbox'][2] for c in glyphs), max(c['bbox'][3] for c in glyphs)]


def _text(glyphs):
    return ''.join(c['text'] for c in glyphs)


def _geometry(page, drawings):
    refs = {f[0] for f in page.get_fonts() if f[3] == FONT + '-Identity-H'}
    if not refs or {sha256(page.parent.extract_font(ref)[3]).hexdigest() for ref in refs} != {FONT_HASH}:
        return set(), []
    origins = {tuple(round(v, 2) for v in origin) for span in page.get_texttrace() if span['font'] == FONT
               for _, gid, origin, _ in span['chars'] if gid == RADICAL_GLYPH}
    strokes = [tuple(sorted((a, b), key=lambda p: p.x)) for path in drawings if path['type'] == 's'
               for code, *points in path['items'] if code == 'l' for a, b in [points]]
    return origins, strokes


def _radicand(glyphs, baseline, em):
    result = []
    for c in glyphs:
        value = c['text']
        shift = c['origin'][1]-baseline
        if abs(shift) <= .8 and re.fullmatch(r'[A-Za-zα-ω0-9.]', value):
            result.append(value)
        elif (em*.10 <= shift <= em*.6 and effective_em(c) < em*.83 and value.isdecimal()
              and result and result[-1][-1].isalpha()):
            result.append('_{'+value+'}')
        else:
            return None
    return ''.join(result) if result else None


def radical_records(page, chars, drawings):
    """Require the matching font glyph, rising segment and its contiguous overbar."""
    marks = [c for c in chars if c['text'] == '㊣']
    if not marks:
        return []
    origins, strokes = _geometry(page, drawings)
    if not origins:
        return []
    ordered = sorted((c for c in chars if c['text'].strip()), key=lambda c: c['origin'][0])
    records = []
    for mark in marks:
        x, y = mark['origin']
        if tuple(round(v, 2) for v in mark['origin']) not in origins:
            continue
        joined = [(lo, top, end) for lo, top in strokes
                  if x < lo.x < x+mark['size']*.4 and 0 < y-lo.y < mark['size']*.2
                  and 2 <= top.x-lo.x <= mark['size']*.6 and lo.y-top.y > mark['size']*.3
                  for start, end in strokes if abs(start.x-top.x) <= .15 and abs(start.y-top.y) <= .15
                  and abs(start.y-end.y) <= .15 and 2 <= end.x-start.x <= 70]
        if len(joined) != 1:
            continue
        lo, top, end = joined[0]
        under = [c for c in ordered if c is not mark and top.x-.45 <= c['origin'][0] < end.x-.15
                 and top.y+1 < c['origin'][1] < lo.y+mark['size']*.25]
        if not under or max(c['bbox'][2] for c in under) > end.x+.6:
            continue
        base, *tail = under
        baseline = base['origin'][1]
        em = effective_em(base)
        value = _radicand(under, baseline, em)
        if not value:
            continue
        index = [c for c in ordered if c is not mark and lo.x-1.5 <= c['origin'][0] < top.x-1
                 and top.y+1 <= c['origin'][1] <= baseline-1.5 and effective_em(c) < em*.83]
        if index and (len(index) != 1 or not re.fullmatch(r'[2-9]', index[0]['text'])):
            continue
        parts = [*index, mark, *under]
        root = '√' if not index else '∛' if index[0]['text'] == '3' else 'root[' + index[0]['text'] + ']'
        rendered = root + (value if value.isdecimal() and len(value) == 1 else '('+value+')')
        # A printed pair of brackets supplies the base for the entire raised
        # exponent. Parse it only when both brackets and a complete exponent exist.
        left = [c for c in ordered if c['text'] in '（(' and x-em <= c['origin'][0] < x
                and abs(c['origin'][1]-baseline) <= .8]
        right = [c for c in ordered if c['text'] in '）)' and end.x-.1 <= c['origin'][0] < end.x+em*.4
                 and abs(c['origin'][1]-baseline) <= .8]
        exponent = ''
        if len(left) == len(right) == 1 and not tail and not index:
            start_x = right[0]['origin'][0]
            raised = [c for c in ordered if start_x+em*.35 < c['origin'][0] < start_x+em*4
                      and em*.30 < baseline-c['origin'][1] < em*.67]
            exponent_raw = _text(raised)
            if (re.fullmatch(r'[（(][A-Za-z0-9α-ω]+(?:[+−-][A-Za-z0-9α-ω]+)+[）)]', exponent_raw)
                    and raised[-1]['origin'][0] - raised[0]['origin'][0] < em*2):
                parts = [left[0], *parts, right[0], *raised]
                exponent = exponent_raw[1:-1].replace('-', '−')
                rendered = '('+rendered+')^('+exponent+')'
        anchor = min(parts, key=lambda c: c['id'])
        region = _box(parts)
        x0, _, x1, _ = region
        if not exponent:
            x0, x1 = x, end.x
        records.append({'kind': 'embedded_radical', 'ids': [c['id'] for c in parts], 'raw': _text(parts),
                        'rendered': rendered, 'bbox': region, 'anchor': anchor['id'],
                        'line': (base['block'], base['line']), 'layout_origin': [x0, baseline],
                        'layout_bbox': [x0, base['bbox'][1], x1, base['bbox'][3]],
                        'layout_size': em, 'font_sha256': FONT_HASH, 'glyph_ids': [RADICAL_GLYPH],
                        'radicand': value, 'index': _text(index) or '2', 'exponent': exponent or None,
                        'geometry': [[lo.x, lo.y], [top.x, top.y], [end.x, end.y]]})
    return records
