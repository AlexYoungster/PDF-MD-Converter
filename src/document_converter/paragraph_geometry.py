"""Recover printed paragraph geometry and attached tolerance runs."""

from collections import defaultdict
import re
from statistics import median

from .glyph_layout import effective_em


_SIGNED = re.compile(r'[+−-]\d+(?:\.\d+)?')
_BOUND = re.compile(r'[+−-]?\d+(?:\.\d+)?')
_NOMINAL = re.compile(r'(?:[ϕφΦ⌀Ø]\s*)?\d+(?:\.\d+)?\s*$')
_UNIT = re.compile(r'^\s*(?:mm|cm|μm|µm|m)(?![a-zA-Z])')


def _size(line):
    return median(effective_em(c) for c in line['chars'] if c['text'].strip())


def merge_tolerance_runs(lines, render):
    """Attach a paired raised/lowered number only when the nominal and unit bracket it."""
    separate = {i: ''.join(line['raw'].split()) for i, line in enumerate(lines)}
    tolerances = []
    for i, upper in enumerate(lines):
        if not _SIGNED.fullmatch(separate[i]):
            continue
        for j, lower in enumerate(lines):
            if not _BOUND.fullmatch(separate[j]) or not 1 < lower['y'] - upper['y'] < 16:
                continue
            if min(upper['right'], lower['right']) <= max(upper['x'], lower['x']) + .1:
                continue
            size = max(_size(upper), _size(lower))
            for left_id, left in enumerate(lines):
                size_or_deviation_label = (_NOMINAL.search(left['raw']) or
                                           re.search(r'(?:极限偏差|上、下偏差)\s*(?:为|[:：])\s*$', left['raw']))
                if not size_or_deviation_label or left_id in {i, j} or not re.search(r'[\u3400-\u9fffϕφΦ⌀Ø]', left['raw']):
                    continue
                if not upper['y'] + .8 < left['y'] < lower['y'] - .8:
                    continue
                em = _size(left)
                if size >= em * .82 or not -.5 <= upper['x'] - left['right'] <= em * .6:
                    continue
                if not -.5 <= lower['x'] - left['right'] <= em * .9:
                    continue
                for right_id, right in enumerate(lines):
                    if (right_id not in {i, j, left_id} and abs(right['y'] - left['y']) <= 1.2
                            and -.4 <= right['x'] - max(upper['right'], lower['right']) <= em * .8
                            and _UNIT.match(right['raw'])):
                        tolerances.append((i, j, left_id, right_id))
    uses = defaultdict(int)
    for group in tolerances:
        for index in group:
            uses[index] += 1
    consumed = set()
    for i, j, left_id, right_id in tolerances:
        if any(uses[index] != 1 for index in (i, j, left_id, right_id)):
            continue
        upper, lower, left, right = (lines[index] for index in (i, j, left_id, right_id))
        script = '^{'+separate[i]+'}_{'+separate[j]+'}'
        # Keep the recovered script attached to the first glyph of its own
        # run. Its remaining glyphs still retain their original IDs and boxes.
        display = [dict(c, paragraph_display=script if k == 0 else '')
                   for k, c in enumerate(upper['chars'] + lower['chars'])]
        joined = left['chars'] + display + right['chars']
        boxes = [[min(c['bbox'][0] for c in row['chars']), min(c['bbox'][1] for c in row['chars']),
                  max(c['bbox'][2] for c in row['chars']), max(c['bbox'][3] for c in row['chars'])]
                 for row in (upper, lower)]
        left.update(chars=joined, ids=[c['id'] for c in joined], text=render(joined),
                    raw=render(joined), right=right['right'], block=right['block'],
                    tolerance={'upper': separate[i], 'lower': separate[j], 'boxes': boxes})
        consumed.update((i, j, right_id))
    retained = [line for index, line in enumerate(lines) if index not in consumed]
    return _merge_split_tolerances(retained, render)


def _merge_split_tolerances(lines, render):
    """Rejoin a physical line when PDF text runs interleave deviations and prose."""
    from .glyph_layout import paired_deviations

    eligible = [line for line in lines if not line.get('tolerance') and
                not any(c.get('layout_order') is not None for c in line['chars'])]
    bands = []
    for char in sorted((c for line in eligible for c in line['chars'] if c['text'].strip()),
                       key=lambda c: c['origin'][1]):
        y = char['origin'][1]
        if not bands or y - bands[-1]['baseline'] > .65:
            bands.append({'baseline': y, 'chars': []})
        bands[-1]['chars'].append(char)
    for band in bands:
        band['em'] = median(effective_em(c) for c in band['chars'])
    claims = paired_deviations(bands, allow_multiple_lines=True)
    owners = {i: line for line in eligible for i in line['ids']}
    grouped = defaultdict(list)
    for claim in claims:
        line = owners[claim['base_character_ids'][-1]]
        grouped[round(median(c['origin'][1] for c in line['chars']
                             if c['id'] in claim['base_character_ids']), 1)].append(claim)
    used_lines, replacements = set(), {}
    for y, scripts in grouped.items():
        anchor_ids = {s['base_character_ids'][-1]: [] for s in scripts}
        for script in scripts:
            anchor_ids[script['base_character_ids'][-1]].append(script)
        claimed = {i for s in scripts for i in s['character_ids']}
        picked = [line for line in eligible if claimed.intersection(line['ids']) or
                  any(i in line['ids'] for i in anchor_ids)]
        main = [c for line in picked for c in line['chars'] if c['id'] not in claimed and c['text'].strip()]
        if not main:
            continue
        em = median(effective_em(c) for c in main)
        # Add nearby suffix runs only on the same printed baseline. This includes
        # a suffix beginning with a unit after a run containing only a deviation.
        right = max(c['bbox'][2] for c in main + [c for line in picked for c in line['chars'] if c['id'] in claimed])
        for line in sorted(eligible, key=lambda line: line['x']):
            if line in picked or not _UNIT.match(line['raw']):
                continue
            if abs(line['y']-y) <= .7 and -.5 <= line['x']-right <= em*1.3:
                picked.append(line)
                right = line['right']
        if any(line['line'] in used_lines for line in picked):
            continue
        joined = sorted((c for line in picked for c in line['chars'] if c['id'] not in claimed),
                        key=lambda c: (c['bbox'][0], c['id']))
        markup, evidence = [], []
        glyphs = {c['id']: c for line in picked for c in line['chars']}
        for c in joined:
            markup.append(c)
            if c['id'] not in anchor_ids:
                continue
            upper, lower = sorted(anchor_ids[c['id']], key=lambda s: s['baseline_shift'])
            values = '^{'+upper['value']+'}_{'+lower['value']+'}'
            ids = upper['character_ids'] + lower['character_ids']
            markup.extend(dict(glyphs[i], paragraph_display=values if index == 0 else '')
                          for index, i in enumerate(ids))
            evidence.append({'upper': upper['value'], 'lower': lower['value'],
                             'boxes': [upper['bbox'], lower['bbox']]})
        if set(c['id'] for c in markup) != {i for line in picked for i in line['ids']}:
            continue
        first = min(picked, key=lambda line: line['x'])
        used_lines.update(line['line'] for line in picked)
        text = render(markup)
        replacements[first['line']] = first | {'chars': markup, 'ids': [c['id'] for c in markup],
                                                'text': text, 'raw': text, 'y': y,
                                                'right': max(line['right'] for line in picked),
                                                'tolerance': evidence[0], 'deviation_pairs': evidence}
    return [replacements.get(line['line'], line) for line in lines
            if line['line'] not in used_lines or line['line'] in replacements]


def paragraph_boxes(blocks, chars):
    """Export a set of tight line rectangles, including detached script glyphs."""
    by_id = {c['id']: c for c in chars}
    for block in blocks:
        lines = defaultdict(list)
        for ident in block['character_ids']:
            char = by_id[ident]
            if char['text'].strip():
                lines[char['block'], char['line']].append(char['bbox'])
        block['line_boxes'] = [[min(b[0] for b in boxes), min(b[1] for b in boxes),
                                max(b[2] for b in boxes), max(b[3] for b in boxes)] for boxes in lines.values()]
    return blocks
