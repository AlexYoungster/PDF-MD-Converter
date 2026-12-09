"""Recover complete equation rows from ruled fractions and displaced glyphs."""

from collections import Counter
from dataclasses import dataclass
import re
from statistics import median

from .fraction_layout import detect_fractions, horizontal_runs, ratio_syntax
from .glyph_layout import effective_em


_NORMAL = str.maketrans('（）［］−', '()[]-')
_TOKEN = re.compile(r'[A-Za-zΑ-Ωα-ω0-9.°()+\-×·*/=≈\[\]]')
_FUNCTIONS = {'sin', 'cos', 'tan', 'cot', 'csc', 'sec'}


@dataclass(frozen=True)
class Node:
    text: str
    x: float
    y: float
    right: float
    em: float
    ids: tuple[int, ...]
    tree: dict | None = None


def _glyph(char):
    x, y = char['origin']
    text = char['text'].translate(_NORMAL)
    return Node(text, x, y, char['bbox'][2], effective_em(char), (char['id'],))


def _validate(text, *, equation=False):
    """Check balanced grouping, complete arithmetic terms and equality chains."""
    tokens = re.findall(r'\d+(?:\.\d+)?°?|[A-Za-zΑ-Ωα-ω]+|[_^]|[^\w\s]', text)
    if ''.join(tokens) != text or len(tokens) > 128:
        return False
    stack = []
    expect_value = True
    equals = 0
    for token in tokens:
        if token in ('(', '[', '{'):
            stack.append(token)
            if len(stack) > 12:
                return False
            expect_value = True
        elif token in (')', ']', '}'):
            if expect_value or not stack or stack.pop() != {')': '(', ']': '[', '}': '{'}[token]:
                return False
        elif token in ('=', '≈'):
            if not equation or expect_value or stack:
                return False
            equals += 1
            expect_value = True
        elif token in ('+', '-', '*', '×', '·', '/', '^', '_'):
            if expect_value and token not in ('+', '-'):
                return False
            expect_value = True
        elif re.fullmatch(r'\d+(?:\.\d+)?°?|[A-Za-zΑ-Ωα-ω]+', token):
            expect_value = False
        else:
            return False
    return not (expect_value or stack) and (not equation or equals > 0)


def _line(nodes, baseline, em):
    """Attach all small runs to the immediately preceding physical token."""
    ordered = sorted(nodes, key=lambda n: n.x)
    main = [n for n in ordered if abs(n.y - baseline) <= .96 and n.em >= em*.83]
    small = [n for n in ordered if n not in main]
    if not main or any(b.x-a.right > em*2 for a, b in zip(main, main[1:])):
        return None
    scripts = {}
    for node in small:
        if (node.tree or node.em >= em*.83 or not em*.12 <= abs(node.y-baseline) <= em*.6
                or not re.fullmatch(r'[A-Za-zΑ-Ωα-ω0-9]', node.text)):
            return None
        host = next((n for n in reversed(main) if n.x < node.x), None)
        role = '^' if node.y < baseline else '_'
        if not host or host.tree or not re.fullmatch(r'[A-Za-zΑ-Ωα-ω0-9)\]]', host.text):
            return None
        run = scripts.setdefault((host.ids, role), [])
        previous = run[-1] if run else host
        if not (-em*.45 if previous.text in (')', ']') else -.4) <= node.x-previous.right <= em*.33:
            return None
        if run and abs(node.y-previous.y) > .6:
            return None
        run.append(node)
    parts, ids = [], []
    index = 0
    while index < len(main):
        node = main[index]
        # The argument occupies the raised/lowered lanes of a witnessed bar.
        # Consume a contiguous three-letter function as part of that operand.
        fn = ''.join(n.text for n in main[index:index+3])
        if fn in _FUNCTIONS and index+3 < len(main) and main[index+3].tree:
            function = main[index:index+3]
            argument = main[index+3]
            if (any(not -.4 <= b.x-a.right <= em*.3 for a, b in zip(function, function[1:]))
                    or any((n.ids, role) in scripts for n in function for role in ('^', '_'))
                    or not -.4 <= argument.x - function[-1].right <= em*.8):
                return None
            parts.append(fn + '(' + argument.text + ')')
            ids.extend(i for n in main[index:index+4] for i in n.ids)
            index += 4
            continue
        parts.append(node.text)
        ids.extend(node.ids)
        for role in ('^', '_'):
            run = scripts.get((node.ids, role), [])
            if run:
                parts.append(role + '{' + ''.join(n.text for n in run) + '}')
                ids.extend(i for n in run for i in n.ids)
        index += 1
    return ''.join(parts), ids


def _operand(nodes, left, right, bar_y, sign, em):
    lane = [n for n in nodes if left-.5 <= n.x < right-.12
            and .10*em < sign*(n.y-bar_y) < 1.85*em]
    near = lane if any(n.tree for n in lane) else [n for n in lane if abs(n.y-bar_y) < 1.48*em]
    anchors = [n for n in near if n.em >= em*.83]
    if not anchors:
        return None
    nearest = min(anchors, key=lambda n: abs(n.y-bar_y))
    group = [n for n in near if abs(n.y-nearest.y) <= (.96 if n.em >= em*.83 else em*.62)]
    if len(group) != len(near):
        return None
    # Printed CJK brackets may have a glyph box wider than their advance.
    extent = max(min(n.right, right) for n in group) - min(n.x for n in group)
    center = min(n.x for n in group) + extent/2
    if (abs(center-(left+right)/2) > max(1.3, (right-left)*.24)
            or any(n.right > right+.75 and n.text not in '()[]' for n in group if not n.tree)):
        return None
    result = _line(group, nearest.y, em)
    if not result or not _validate(result[0]):
        return None
    return result


def _bar_candidates(drawings, bbox):
    x0, y0, x1, y1 = bbox
    verticals = [(a.x, min(a.y, b.y), max(a.y, b.y)) for d in drawings for item in d['items']
                 if item[0] == 'l' for a, b in [item[1:]] if abs(a.x-b.x) < .3 and abs(a.y-b.y) >= 2]
    for run in horizontal_runs(drawings):
        left, y, right, _ = run['bar']
        if not (x0+1 < left < right < x1-1 and y0+1 < y < y1-1 and 5 <= right-left <= 70):
            continue
        if not any(min(abs(x-left), abs(x-right)) < .6 and low-.6 <= y <= high+.6 for x, low, high in verticals):
            yield run['bar']


def _record(rendered, ids, original, bbox, baseline, em, fractions):
    glyphs = [original[i] for i in ids]
    left = min(c['bbox'][0] for c in glyphs)
    right = max(c['bbox'][2] for c in glyphs)
    return {'kind': 'compound_equation', 'anchor': min(ids), 'ids': ids,
            'raw': ''.join(c['text'] for c in glyphs), 'rendered': rendered,
            'bbox': [left, min(c['bbox'][1] for c in glyphs), right, max(c['bbox'][3] for c in glyphs)],
            'layout_origin': [left, baseline], 'layout_bbox': [left, baseline-em*.75, right, baseline+em*.25],
            'layout_size': em, 'rule_bbox': list(bbox), 'fractions': fractions}


def _inline_records(original, bbox):
    """Attach a bracket exponent in an inline division, including a witnessed wrap."""
    lines = {}
    for char in original.values():
        lines.setdefault((char['block'], char['line']), []).append(char)
    ordered = sorted(lines.values(), key=lambda line: min(c['origin'][1] for c in line))
    for index, line in enumerate(ordered):
        # Strip a prose prefix at the source boundary. Incomplete or unsupported
        # suffixes remain in the original layout.
        suffix = []
        for char in reversed(line):
            if not _TOKEN.fullmatch(char['text'].translate(_NORMAL)):
                break
            suffix.append(char)
        suffix.reverse()
        if not {'=', '/'} <= {c['text'] for c in suffix}:
            continue
        em = median(effective_em(c) for c in suffix)
        baseline = median(c['origin'][1] for c in suffix if effective_em(c) >= em*.83)
        first = _line([_glyph(c) for c in suffix], baseline, em)
        if not first or not re.search(r'[)\]]\^\{[0-9]+\}/', first[0]):
            continue
        rendered, ids = first
        if rendered.endswith('/') and index + 1 < len(ordered):
            following = ordered[index + 1]
            next_baseline = median(c['origin'][1] for c in following)
            if not (following[0]['text'] in '（([' and em < next_baseline-baseline < em*2.1
                    and suffix[0]['origin'][0] <= following[0]['origin'][0] <= suffix[0]['origin'][0]+em*4
                    and all(_TOKEN.fullmatch(c['text'].translate(_NORMAL)) for c in following)):
                continue
            continuation = _line([_glyph(c) for c in following], next_baseline, em)
            if not continuation:
                continue
            rendered += continuation[0]
            ids += continuation[1]
        if _validate(rendered, equation=True):
            yield _record(rendered, ids, original, bbox, baseline, em, [])


def compound_records(chars, drawings, bbox):
    """Accept equation rows whose recognized operators account for all local glyphs."""
    original = {c['id']: c for c in chars if c['text'].strip()}
    if not any(c['text'] == '=' for c in original.values()):
        return []
    glyphs = [_glyph(c) for c in original.values() if _TOKEN.fullmatch(c['text'].translate(_NORMAL))]
    bars = list(_bar_candidates(drawings, bbox))
    if len(bars) > 16 or len(glyphs) > 220:
        return []
    if not bars:
        return list(_inline_records(original, bbox))
    nodes = glyphs[:]
    for left, y, right, _ in sorted(bars, key=lambda bar: bar[2]-bar[0]):
        local = [n.em for n in glyphs if left-.5 <= n.x < right and abs(n.y-y) < 12 and n.text not in '()[]']
        if not local:
            continue
        em = median(sorted(local)[len(local)//2:])
        numerator = _operand(nodes, left, right, y, -1, em)
        denominator = _operand(nodes, left, right, y, 1, em)
        if not numerator or not denominator or denominator[0] in {'0', '0.0'}:
            continue
        ids = numerator[1] + denominator[1]
        children = [n.tree for n in nodes if n.tree and set(n.ids) <= set(ids)]
        bar = [left, y, right, y]
        tree = {'operator': 'divide', 'bar': bar, 'numerator': numerator[0], 'denominator': denominator[0],
                'numerator_ids': numerator[1], 'denominator_ids': denominator[1], 'children': children}
        text = f'(({numerator[0]})/({denominator[0]}))'
        nodes = [n for n in nodes if not set(n.ids).intersection(ids)]
        nodes.append(Node(text, left, y+em*.30, right, em, tuple(ids), tree))
    records = []
    for eq in (n for n in nodes if n.text == '='):
        if any(eq.ids[0] in r['ids'] for r in records):
            continue
        em = eq.em
        line = [n for n in nodes if abs(n.y-eq.y) <= (1.15 if n.em >= em*.83 else em*.60)]
        fractions = [n for n in line if n.tree]
        if not fractions or not any(n.x < eq.x for n in line):
            continue
        # '=' has a shorter glyph on some fonts, so use the normal main
        # baseline including the newly assembled fraction boxes.
        baseline = median(n.y for n in line if n.em >= em*.83)
        result = _line(line, baseline, em)
        if not result or not _validate(result[0], equation=True):
            continue
        rendered, ids = result
        if len(fractions) == 1 and not fractions[0].tree['children'] and not any(
                mark in rendered for mark in ('°', '^{', '_{')):
            continue
        if len(set(ids)) != len(ids):
            continue
        used = [original[i] for i in ids]
        x0 = min(c['bbox'][0] for c in used)
        x1 = max(c['bbox'][2] for c in used)
        origins = [c['origin'][1] for c in used]
        if any(i not in ids and x0-.2 <= c['origin'][0] < x1-.2
               and min(origins)-.35 <= c['origin'][1] <= max(origins)+.35 for i,c in original.items()):
            continue
        used_bars = []
        def walk(tree):
            used_bars.append(tree['bar'])
            for child in tree['children']:
                walk(child)
        for fraction in fractions:
            walk(fraction.tree)
        if any(bar not in used_bars and x0-.5 <= bar[0] < bar[2] <= x1+.5
               and min(origins) < bar[1] < max(origins) for bar in bars):
            continue
        records.append(_record(rendered, ids, original, bbox, baseline, em, [n.tree for n in fractions]))
    counts = Counter(i for record in records for i in record['ids'])
    return [record for record in records if all(counts[i] == 1 for i in record['ids'])]


def compound_matches(record, chars, drawings, bbox):
    """Replay the entire owning cell to check the operation tree and glyph bindings."""
    if record.get('rule_bbox') != list(bbox) or record.get('source_bbox') != record.get('bbox'):
        return False
    keys = ('anchor', 'ids', 'bbox', 'raw', 'rendered', 'fractions')
    return any(all(record.get(k) == candidate[k] for k in keys)
               for candidate in compound_records(chars, drawings, bbox))


def fraction_range_records(chars, fractions, vectors):
    """Rejoin a parenthesized interval around a retained legacy fraction."""
    by_id = {c['id']: c for c in chars}
    for vector in vectors:
        x0, y, x1, _ = vector['bar']
        first = by_id[vector['anchor']]
        em = (vector['layout_bbox'][3] - vector['layout_bbox'][1]) / .9
        baseline = vector['layout_origin'][1]
        same_block = [c for c in chars if c['block'] == first['block']]
        options = [f for f in fractions if x1 < f['bar'][0] <= x1+em*1.5 and abs(f['bar'][1]-y) <= .25
                   and all(by_id[i]['block'] == first['block'] for i in f['character_ids'])]
        if len(options) != 1:
            continue
        second, = options
        rx0, _, rx1, _ = second['bar']
        operands = set(vector['ids']) | set(second['character_ids'])
        interval = [c for c in same_block if c['id'] not in operands and c['text'].strip()
                    and x0-em <= c['origin'][0] <= rx1+em*1.15 and abs(c['origin'][1]-baseline) <= em*.49]
        interval.sort(key=lambda c: c['origin'][0])
        if len(interval) != 4 or not re.fullmatch(r'\([～~]\)[A-Za-z]', ''.join(c['text'] for c in interval).translate(_NORMAL)):
            continue
        opening, separator, closing, factor = interval
        if not (opening['origin'][0] < x0 < x1 <= separator['origin'][0] < rx0 < rx1 <= closing['origin'][0]
                and abs(factor['origin'][1]-baseline) <= .8
                and 0 <= factor['origin'][0]-closing['bbox'][2] <= em*.6):
            continue
        lines = {(c['block'], c['line']) for c in [*interval, *(by_id[i] for i in operands)]}
        tail = [c for c in same_block if (c['block'], c['line']) in lines and c['id'] not in operands
                and c['id'] not in {v['id'] for v in interval} and c['text'].strip()]
        if any(c['origin'][0] <= factor['origin'][0] or abs(c['origin'][1]-baseline) > 1.2 for c in tail):
            continue
        ratio = ratio_syntax(second['numerator'], second['denominator'])
        rendered = (separator['text'] + ratio[0] + second['numerator'] + ratio[1]
                    + second['denominator'] + ratio[2] + ')' + factor['text'])
        for part, rank, glyphs in [('(', -.25, [opening]), (rendered, .25, [separator,
                                    *(by_id[i] for i in second['character_ids']), closing, factor])]:
            ids = [c['id'] for c in glyphs]
            left = glyphs[0]['origin'][0]
            right = max(c['bbox'][2] for c in glyphs)
            yield {'kind': 'fraction_range_part', 'anchor': ids[0], 'ids': ids,
                   'raw': ''.join(c['text'] for c in glyphs), 'rendered': part, 'first_fraction': vector['id'],
                   'second_bar': second['bar'], 'line': tuple(vector['line']), 'order': vector['order']+rank,
                   'layout_origin': [left, baseline], 'layout_size': em,
                   'layout_bbox': [left, baseline-em*.7, right, baseline+em*.2],
                   'bbox': [min(c['bbox'][0] for c in glyphs), min(c['bbox'][1] for c in glyphs),
                            right, max(c['bbox'][3] for c in glyphs)], 'reflow_lines': sorted(lines)}


def verify_compound_expressions(structure, chars, drawings, ordered_ids):
    """Replay added expressions against native glyphs inside the recorded owner."""
    from .pdf_tables import inside

    errors = []
    for table in structure.get('tables', []):
        for cell in table['cells']:
            if any(r['kind'] == 'fraction_range_part' for r in cell.get('expressions', [])):
                errors.append(f'{cell["evidence_id"]}: prose interval assigned to a table cell')
            records = [r for r in cell.get('expressions', []) if r['kind'] == 'compound_equation']
            if not records:
                continue
            present = [c for c in chars if inside(c, cell['bbox'])]
            for record in records:
                if (record.get('location') != 'table_cell' or cell.get('fractions')
                        or not compound_matches(record, present, drawings, cell['bbox'])):
                    errors.append(f'{record["id"]}: compound operation or owning cell differs from PDF')
    body = structure.get('body_expressions', [])
    if any(r['kind'] == 'compound_equation' for r in body):
        errors.append('compound table cell expression assigned to prose')
    ranges = [r for r in body if r['kind'] == 'fraction_range_part']
    if not ranges:
        return errors
    vectors = {r['id']: r for r in body if r['kind'] == 'vector_fraction'}
    fractions = detect_fractions(chars, drawings)
    for ident in {r.get('first_fraction') for r in ranges}:
        pair = [r for r in ranges if r.get('first_fraction') == ident]
        expected = list(fraction_range_records(chars, fractions, [vectors[ident]])) if ident in vectors else []
        keys = ('anchor', 'ids', 'raw', 'bbox', 'rendered', 'second_bar', 'first_fraction')
        if (len(expected) != 2 or len(pair) != 2 or any(r.get('source_bbox') != r.get('bbox')
                or r.get('location') != 'body' or any(r.get(k) != candidate[k] for k in keys)
                for r, candidate in zip(pair, expected))):
            errors.append(f'{ident}: fraction interval or enclosing operands differ from PDF')
            continue
        ordered = [pair[0]['id'], ident, pair[1]['id']]
        blocks = [block['expression_refs'] for block in structure.get('body_expression_blocks', [])]
        in_markdown = any(ordered_ids[i:i+3] == ordered for i in range(len(ordered_ids)))
        in_block = any(refs[i:i+3] == ordered for refs in blocks for i in range(len(refs)))
        if not in_markdown or not in_block:
            errors.append(f'{ident}: fraction interval parts are outside their parent expression')
    return errors
