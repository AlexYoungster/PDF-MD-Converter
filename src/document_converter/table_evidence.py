"""Physical table anchors, unresolved assignments and continuation evidence."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import html
import json
import re

import pymupdf


def select_pages(spec, total):
    if spec is None:
        return list(range(1, total + 1))
    pages = set()
    for item in spec.split(','):
        match = re.fullmatch(r'\s*(\d+)(?:\s*-\s*(\d+))?\s*', item)
        if not match:
            raise ValueError(f'无效 PDF 页范围 {item!r}')
        lo, hi = int(match[1]), int(match[2] or match[1])
        if not 1 <= lo <= hi <= total:
            raise ValueError(f'PDF 页范围须在 1–{total} 之间')
        pages.update(range(lo, hi + 1))
    return sorted(pages)


CAPTION = re.compile(r'^表\s*(\d+(?:\s*[-.－—．]\s*\d+)+)\s*(?!所示|中|为)\S')
CONTINUED = re.compile(r'^(?:[（(]\s*续(?:表)?\s*[）)]|续\s*表)\s*$')


def compact(text):
    return ''.join(text.split())


def glyph_digest(text):
    return sha256(''.join(sorted(compact(text))).encode('utf-8')).hexdigest()


def source_bbox(box, inverse):
    return list(pymupdf.Rect(box) * inverse)


def block_bbox(block, glyphs):
    boxes = [pymupdf.Rect(glyphs[i]['bbox']) for i in block['character_ids'] if glyphs[i]['text'].strip()]
    if not boxes:
        return None
    box = boxes[0]
    for part in boxes[1:]:
        box |= part
    return box


def cell_attributes(cell):
    if 'evidence_id' not in cell:
        return ''
    attrs = {'id': cell['evidence_id'], 'data-row': cell['row'], 'data-column': cell['column'],
             'data-pdf-bbox': ','.join(f'{n:.3f}' for n in cell['source_bbox']),
             'data-review': ' '.join(cell.get('review_codes', []))}
    if cell.get('graphics'):
        attrs['data-graphic-refs'] = ' '.join(graphic['id'] for graphic in cell['graphics'])
    return ''.join(f' {name}="{html.escape(str(value), quote=True)}"' for name, value in attrs.items())


_LEGACY_NOTICE = re.compile(
    r'(?m)^(<div data-evidence-id="p\d+-t\d+" data-extraction="review_required" '
    r'data-logical-table-id="[^"\r\n]*" data-continues="[^"\r\n]*"></div>\r?\n\r?\n)'
    r'> 表格需复核，暂停自动知识抽取。[^\r\n]*\r?\n\r?\n'
)
_LEGACY_SUMMARY = re.compile(
    r'(?m)^(<!-- TABLE:p\d+-t\d+ -->\r?\n!\[完整表格 · PDF 第 \d+ 页\]\([^\r\n]+\)'
    r'\r?\n\r?\n<details>\r?\n)'
    r'<summary>展开保留的原表文字（网格(?:待复核|不确定，未推断行列)）</summary>(?=\r?$)'
)


def strip_legacy_table_notices(markdown):
    """Remove the generated prose from saved table wrappers."""
    markdown = _LEGACY_NOTICE.sub(r'\1', markdown)
    return _LEGACY_SUMMARY.sub(r'\1<summary>展开原表文字</summary>', markdown)


def table_summary(table):
    if table.get('fallback'):
        return '展开原表文字'
    return f'展开表格文本（{table["rows"]} 行 × {table["columns"]} 列，保留合并单元格）'


def render_table_block(table, page, editable):
    evidence = table.get('evidence', {})
    lineage = evidence.get('continuation') or {}
    attrs = {'data-evidence-id': table['id'], 'data-extraction': evidence.get('extraction', 'legacy'),
             'data-logical-table-id': lineage.get('logical_table_id') or '',
             'data-continues': lineage.get('previous_fragment_id') or ''}
    metadata = ' '.join(f'{key}="{html.escape(value, quote=True)}"' for key, value in attrs.items())
    return '\n'.join([f'<!-- TABLE:{table["id"]} -->',
                      f'![完整表格 · PDF 第 {page} 页]({table["image"]})', '',
                      '<details>', f'<summary>{table_summary(table)}</summary>', '',
                      f'<div {metadata}></div>', '', editable, '', '</details>'])


def _header_signature(table):
    return [(c['column'], c['rowspan'], c['colspan'], compact(c['text']))
            for c in table['cells'] if c['row'] == 0 and not c.get('geometry_gap')]


def _same_grid(left, right):
    xs, ys = left.get('x_boundaries', []), right.get('x_boundaries', [])
    if not (len(xs) == len(ys) >= 3 and all(abs(x - y) <= 2 for x, y in zip(xs, ys))
            and _header_signature(left) == _header_signature(right)
            and sum(bool(c[-1]) for c in _header_signature(right)) >= 2):
        return False
    if _header_signature(right)[0][-1] != '工序号':
        return True
    left_steps = [compact(c['text']) for c in left['cells'] if c['row'] and not c['column']]
    right_steps = [compact(c['text']) for c in right['cells'] if c['row'] and not c['column']]
    return (bool(left_steps and right_steps) and left_steps[-1].isdecimal() and right_steps[0].isdecimal()
            and int(left_steps[-1]) + 1 == int(right_steps[0]))


def body_expression_reviews(number, glyphs, drawings, inverse):
    from .fraction_layout import detect_fractions

    result = []
    for fraction in detect_fractions(glyphs, drawings):
        box = pymupdf.Rect(fraction['numerator_bbox']) | pymupdf.Rect(fraction['denominator_bbox'])
        result.append({'code': 'body_fraction_scope_unresolved', 'source_bbox': source_bbox(box, inverse),
                       'numerator': fraction['numerator'], 'denominator': fraction['denominator'],
                       'bar': source_bbox(fraction['bar'], inverse)})
    result.extend({'code': 'unresolved_body_glyph', 'source_bbox': source_bbox(glyph['bbox'], inverse),
                   'text': glyph['text']} for glyph in glyphs if glyph['text'] in {'㊣', '�'})
    for index, record in enumerate(result, 1):
        record['id'] = f'p{number:05}-x{index:03}'
    return result


def _nearby_table_labels(table, boxes):
    box = pymupdf.Rect(table['bbox'])
    for text, rect in sorted(boxes, key=lambda item: item[1].y1, reverse=True):
        if min(box.x1, rect.x1) <= max(box.x0, rect.x0) or not -4 <= box.y0 - rect.y1 <= 34:
            continue
        if CONTINUED.fullmatch(text):
            return 'marker', text, rect, None
        match = CAPTION.match(text)
        if match:
            return 'caption', text, rect, compact(match[1])
    return None


def _graphic_evidence(page, tables):
    from .pdf_figures import is_bitmap_rule

    if not tables:
        return

    bitmaps = [(pymupdf.Rect(item['bbox']), item) for item in page.get_image_info()]
    vectors = []
    for path in page.get_drawings():
        for item in path['items']:
            if item[0] == 'l':
                a, b = item[1:3]
                if abs(a.x - b.x) >= 1.5 and abs(a.y - b.y) >= 1.5:
                    vectors.append(pymupdf.Rect(min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)))
            elif item[0] in {'c', 'qu'}:
                vectors.append(pymupdf.Rect(path['rect']))
    for table in tables:
        for cell in table['cells']:
            if cell.get('geometry_gap'):
                continue
            box = pymupdf.Rect(cell['bbox'])
            inner = box + (1, 1, -1, -1)
            if inner.is_empty:
                continue
            images = [dict(kind='bitmap', bbox=list(box & rect)) for rect, item in bitmaps
                      if (inner & rect).get_area() >= 9 and (box & rect).get_area() >= .08 * rect.get_area()
                      and not is_bitmap_rule(rect, item['width'], item['height'])]
            paths = [dict(kind='vector', bbox=list(rect)) for rect in vectors
                     if box.contains(rect) and (inner & rect).get_area() >= 4]
            if images or paths:
                yield cell, images + paths


class TableEvidence:
    def __init__(self, manifest, fingerprint, selected, total):
        self.expected = defaultdict(dict)
        self.selected = set(selected)
        self.previous = []
        self.previous_page = None
        if manifest is None:
            return
        data = json.loads(manifest.read_text(encoding='utf-8-sig'))
        if data.get('version') != 1 or data.get('source_sha256', '').lower() != fingerprint:
            raise ValueError('表格复核标注版本或原书 SHA-256 不一致')
        for rule in data['tables']:
            page, ident = rule['pdf_page'], rule['table_id']
            if not 1 <= page <= total or not re.fullmatch(fr'p{page:05}-t\d+', ident) or ident in self.expected[page]:
                raise ValueError(f'无效或重复的表格复核锚点 {ident}')
            self.expected[page][ident] = rule

    def finish(self):
        missing = [ident for page, tables in self.expected.items() if page in self.selected for ident in tables]
        if missing:
            raise ValueError(f'找不到标注的物理表格 {missing}')

    def annotate(self, number, page, glyphs, blocks, tables, inverse):
        boxes = [(block['text'], rect) for block in blocks if (rect := block_bbox(block, glyphs))]
        by_cell = {}
        for cell, graphics in _graphic_evidence(page, tables):
            by_cell[id(cell)] = [entry | {'source_bbox': source_bbox(entry['bbox'], inverse)} for entry in graphics]
        for table in tables:
            ident = table['id']
            codes = set()
            cell_map = {}
            for cell in table['cells']:
                if cell.get('geometry_gap'):
                    continue
                row, column = cell['row'], cell['column']
                cell.update(evidence_id=f'{ident}-r{row + 1:03}-c{column + 1:03}',
                            source_bbox=source_bbox(cell['bbox'], inverse), review_codes=[])
                cell['native_glyph_sha256'] = glyph_digest(''.join(glyphs[i]['text'] for i in cell['character_ids']))
                cell_map[row, column] = cell
                if graphics := by_cell.get(id(cell)):
                    cell['graphics'] = [graphic | {'id': f'{cell["evidence_id"]}-g{index:02}'}
                                        for index, graphic in enumerate(graphics, 1)]
                    cell['review_codes'].append('diagram_cell')
                    codes.add('diagram_cell')
                if '㊣' in cell['text'] or '�' in cell['text']:
                    cell['review_codes'].append('unresolved_glyph')
                    codes.add('unresolved_glyph')
            for field, code in [('fallback', 'unresolved_grid'), ('geometry_gaps', 'nonrectangular_grid'),
                                ('inferred_rules', 'inferred_row_boundaries')]:
                if table.get(field):
                    codes.add(code)
            label = _nearby_table_labels(table, boxes)
            lineage = None
            if label:
                kind, text, rect, label_number = label
                source = {'text': text, 'bbox': source_bbox(rect, inverse)}
                if kind == 'caption':
                    lineage = {'logical_table_id': ident, 'table_number': label_number, 'witness': source}
                else:
                    candidates = [prior for prior in self.previous if (prior['evidence']['continuation'] or {}).get('logical_table_id')
                                  and _same_grid(prior, table)] if self.previous_page == number - 1 else []
                    if len(candidates) == 1:
                        prior = candidates[0]
                        lineage = {'logical_table_id': prior['evidence']['continuation']['logical_table_id'],
                                   'previous_fragment_id': prior['id'], 'witness': source,
                                   'basis': 'printed_marker_and_identical_header_and_column_edges'}
                    else:
                        lineage = {'logical_table_id': None, 'witness': source}
                        codes.add('unresolved_continuation')
            annotations = []
            rule = self.expected[number].pop(ident, None)
            if rule:
                witness_box = rule['bbox']
                if len(witness_box) != 4 or max(abs(a - b) for a, b in zip(witness_box, table['bbox'])) > 1:
                    raise ValueError(f'复核标注与当前表格坐标不一致 {ident}')
                for issue in rule['issues']:
                    code = issue['code']
                    if not re.fullmatch(r'[a-z][a-z0-9_]*', code) or not issue['note'].strip() or not issue['witnesses']:
                        raise ValueError(f'无效的表格复核事项 {ident}')
                    targets = []
                    for witness in issue['witnesses']:
                        cell = cell_map.get((witness['row'], witness['column']))
                        if (not cell or compact(cell['text']) != compact(witness['text']) or
                                [cell['rowspan'], cell['colspan']] != witness['span']):
                            raise ValueError(f'复核标注与当前单元格不一致 {ident} {witness}')
                        if code not in cell['review_codes']:
                            cell['review_codes'].append(code)
                        if cell['evidence_id'] in targets:
                            raise ValueError(f'重复的单元格复核锚点 {cell["evidence_id"]}')
                        targets.append(cell['evidence_id'])
                    codes.add(code)
                    annotations.append({'code': code, 'note': issue['note'], 'evidence_refs': targets})
            table['evidence'] = {'version': 1, 'source_bbox': source_bbox(table['bbox'], inverse),
                                 'extraction': 'review_required' if codes else 'candidate_only',
                                 'review_codes': sorted(codes), 'annotations': annotations,
                                 'continuation': lineage}
        self.previous, self.previous_page = tables, number
