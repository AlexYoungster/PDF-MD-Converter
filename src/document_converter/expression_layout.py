"""Keep source-backed fractions intact in prose and table cells."""
from collections import defaultdict
from hashlib import sha256
import html
import re

import pymupdf

from .compound_math import fraction_range_records
from .fraction_layout import detect_fractions, ratio_syntax
from .radical_layout import radical_records


_FONT = 'FN-BZ-PK748688'
_FONT_HASH = '19a9f1e559f20ba753245354888d96343b4defef5348d91960a5e83d7aff35b4'
_NUMERATORS = {370: '1', 372: '3', 374: '5'}
_DENOMINATORS = {381: '2', 383: '4', 387: '8'}


def _bounds(glyphs):
    return [min(c['bbox'][0] for c in glyphs), min(c['bbox'][1] for c in glyphs),
            max(c['bbox'][2] for c in glyphs), max(c['bbox'][3] for c in glyphs)]


def font_fractions(page, chars):
    """Decode a known embedded font only when both painted components coincide."""
    if not any(c['text'] == '㊣' for c in chars):
        return []
    fonts = {ref[0] for ref in page.get_fonts() if ref[3] == _FONT + '-Identity-H'}
    if not fonts or {sha256(page.parent.extract_font(ref)[3]).hexdigest() for ref in fonts} != {_FONT_HASH}:
        return []
    native = defaultdict(list)
    for c in chars:
        if c['text'] in '㊣248':
            native[tuple(round(v, 2) for v in c['origin'])].append(c)
    traces = defaultdict(list)
    for span in page.get_texttrace():
        for unicode, gid, origin, _ in span['chars']:
            point = tuple(round(v, 2) for v in origin)
            if point in native:
                traces[point].append((span['font'], chr(unicode) if 0 <= unicode <= 0x10ffff else '', gid))
    result = []
    for point, glyphs in native.items():
        if len(glyphs) != 2 or len(traces[point]) != 2:
            continue
        parts = sorted(traces[point], key=lambda t: t[1] != '㊣')
        (font, mark, numerator), (other, digit, denominator) = parts
        if (font != _FONT or other != _FONT or mark != '㊣' or numerator not in _NUMERATORS
                or _DENOMINATORS.get(denominator) != digit or {c['text'] for c in glyphs} != {mark, digit}
                or int(_NUMERATORS[numerator]) >= int(digit)):
            continue
        first = next(c for c in glyphs if c['text'] == mark)
        second = next(c for c in glyphs if c['text'] == digit)
        result.append({'kind': 'diagonal_fraction', 'numerator': _NUMERATORS[numerator], 'denominator': digit,
                       'raw': mark + digit, 'bbox': _bounds(glyphs), 'origin': list(point),
                       'ids': [first['id'], second['id']], 'font_sha256': _FONT_HASH,
                       'glyph_ids': [numerator, denominator], 'anchor': first['id']})
    return result


class ExpressionLayout:
    def __init__(self, page, chars, number, to_source):
        self.page = page
        self.by_id = {c['id']: c for c in chars}
        self.number = number
        self.to_source = to_source
        self.diagonal = font_fractions(page, chars)
        self.radicals = radical_records(page, chars, page.get_drawings()) if any(c['text'] == '㊣' for c in chars) else []
        self.atoms = {}

    def apply(self, chars, records, *, body=False):
        """Associate one display atom with the IDs of all original components."""
        present = {c['id'] for c in chars}
        atoms, replaced, line_changes = {}, set(), {}
        for info in records:
            if not set(info['ids']) <= present or replaced.intersection(info['ids']):
                continue
            old = self.by_id[info['anchor']]
            if info['kind'] == 'vector_fraction':
                opening, separator, closing = ratio_syntax(info['numerator'], info['denominator'])
                text = opening + info['numerator'] + separator + info['denominator'] + closing
            elif info['kind'] == 'diagonal_fraction':
                # A space keeps the preceding thread designation or integer distinct.
                text = ' ' + '/'.join((info['numerator'], info['denominator']))
            else:
                text = info['rendered']
            tag = chr(0xF0000 + len(self.atoms))
            ident = f'p{self.number:05}-expr-{min(info["ids"]):05}'
            record = info | {'id': ident, 'rendered': text, 'location': 'body' if body else 'table_cell',
                             'source_bbox': list(pymupdf.Rect(info['bbox']) * self.to_source)}
            if info['kind'] == 'vector_fraction':
                record['source_geometry'] = {key: list(pymupdf.Rect(info[key]) * self.to_source)
                                             for key in ('bar', 'numerator_bbox', 'denominator_bbox', 'operator_bbox')}
            self.atoms[tag] = record
            source_line = info.get('line', (old['block'], old['line']))
            origin = info.get('layout_origin', old['origin'])
            order = info.get('order', old['id'])
            # Keep only the denominator's continuation line in the same run as its overlaid numerator.
            if body and info['kind'] == 'diagonal_fraction':
                second = self.by_id[info['ids'][1]]
                line_changes[(second['block'], second['line'])] = source_line
            elif body and info.get('continuation_line'):
                line_changes[info['continuation_line']] = source_line
            if body:
                line_changes.update((line, source_line) for line in info.get('reflow_lines', []))
            atoms[old['id']] = old | {'text': tag, 'block': source_line[0], 'line': source_line[1],
                                      'origin': origin, 'layout_order': order, 'size': info.get('layout_size', old['size']), 'bbox': info['layout_bbox']
                                      if 'layout_bbox' in info else old['bbox']}
            replaced.update(info['ids'])
        return [atoms[c['id']] if c['id'] in atoms else self._move_line(c, line_changes)
                for c in chars if c['id'] not in replaced or c['id'] in atoms]

    @staticmethod
    def _move_line(char, changes):
        target = changes.get((char['block'], char['line']))
        return char | {'block': target[0], 'line': target[1]} if target else char

    def body(self, chars, drawings, tables):
        runs = defaultdict(list)
        for char in chars:
            runs[char['block'], char['line']].append(char)
        vectors = []
        fractions = detect_fractions(chars, drawings)
        for fraction in fractions:
            x0, bar_y, x1, _ = fraction['bar']
            y = sum(fraction['baseline_extent']) / 2
            em = fraction['em']
            operands = [self.by_id[i] for i in fraction['character_ids']]
            bounds = _bounds(operands)
            if any(pymupdf.Rect(bounds).intersects(pymupdf.Rect(box)) for box in tables):
                continue
            operators = []
            for c in chars:
                if c['text'] != '=' or abs(c['origin'][1] - y) > em * .3:
                    continue
                left = c['bbox'][2] <= x0 + .5
                gap = x0 - c['bbox'][2] if left else c['bbox'][0] - x1
                if -.5 <= gap <= em * .8:
                    operators.append((gap, left, c))
            if not operators:
                continue
            operators.sort(key=lambda item: item[0])
            if len(operators) > 1 and operators[1][0] - operators[0][0] <= 1:
                continue
            _, left, anchor = operators[0]
            ids = [c['id'] for c in operands]
            continuation = self._multiplicative_continuation(runs, operands, anchor, fraction, left)
            vectors.append({'kind': 'vector_fraction', 'numerator': fraction['numerator'],
                            'denominator': fraction['denominator'], 'bbox': bounds, 'ids': ids,
                            'raw': fraction['numerator'] + fraction['denominator'], 'anchor': min(ids),
                            'line': (anchor['block'], anchor['line']),
                            'operator_bbox': anchor['bbox'], 'bar': fraction['bar'],
                            'numerator_bbox': fraction['numerator_bbox'], 'denominator_bbox': fraction['denominator_bbox'],
                            'layout_bbox': [x0, y-em*.7, x1, y+em*.2], 'layout_origin': [x0, y],
                            'order': anchor['id'] + (.9 if left else -.9),
                            **({'continuation_line': continuation} if continuation else {})})
        ranges = []
        if self.to_source == pymupdf.Identity:
            retained = [v | {'id': f'p{self.number:05}-expr-{min(v["ids"]):05}'} for v in vectors]
            reserved = {i for record in [*self.diagonal, *vectors, *self.radicals] for i in record['ids']}
            ranges = [part for part in fraction_range_records(chars, fractions, retained)
                      if not reserved.intersection(part['ids'])]
        return self.apply(chars, [*self.diagonal, *vectors, *self.radicals, *ranges], body=True)

    @staticmethod
    def _multiplicative_continuation(runs, operands, anchor, fraction, left):
        """A denominator line may also carry the adjacent parenthesized factor."""
        if not left:
            return None
        ids = {c['id'] for c in operands}
        lower = {(c['block'], c['line']) for c in operands if c['origin'][1] > fraction['bar'][1]}
        if len(lower) != 1:
            return None
        line, = lower
        if line == (anchor['block'], anchor['line']):
            return None
        factor = [c for c in runs[line] if c['id'] not in ids and c['text'].strip()]
        raw = ''.join(c['text'] for c in factor)
        shape = re.fullmatch(r'(?:\([0-9A-Za-zα-ω.×+*/−-]+\)|（[0-9A-Za-zα-ω.×+*/−-]+）)', raw)
        if (shape and all(c['id'] > anchor['id'] for c in factor)
                and 0 <= factor[0]['bbox'][0] - fraction['bar'][2] <= 2 * fraction['em']
                and all(abs(c['origin'][1] - anchor['origin'][1]) <= fraction['em'] * .38 for c in factor)):
            return line
        return None

    def records(self, text):
        return [self.atoms[tag] for tag in text if tag in self.atoms]

    def render(self, text):
        for char in set(text).intersection(self.atoms):
            record = self.atoms[char]
            raw = html.escape(record['raw'], quote=True)
            value = html.escape(record['rendered'])
            figure = f' data-figure-id="{record["figure_id"]}"' if record.get('figure_id') else ''
            text = text.replace(char, f'<span class="source-expression" data-expression-id="{record["id"]}" '
                                      f'data-source-text="{raw}"{figure}>{value}</span>')
        return text

    def visible(self, text):
        return ''.join(self.atoms[c]['rendered'] if c in self.atoms else c for c in text)

    def source(self, text):
        return ''.join(self.atoms[c]['raw'] if c in self.atoms else c for c in text)

    def expand_ids(self, ids):
        witnesses = {record['anchor']: record['ids'] for record in self.atoms.values()
                     if record['location'] == 'body'}
        return [native for ident in ids for native in witnesses.get(ident, [ident])]

    def bind_figures(self, figures):
        for record in self.atoms.values():
            if record['kind'] != 'vector_fraction':
                continue
            x0, y0, x1, _ = record['bbox']
            candidates = [f['id'] for f in figures if f.get('caption_bbox')
                          and f['bbox'][0] <= (x0 + x1) / 2 <= f['bbox'][2]
                          and 0 <= y0 - f['caption_bbox'][3] <= 48]
            if len(candidates) == 1:
                record['figure_id'] = candidates[0]
