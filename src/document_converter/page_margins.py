"""Identify running text using position and recurrence in the source PDF."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import re
import unicodedata

import pymupdf


_PAGE_LABEL = re.compile(r"(?:page\s*\d{1,5}(?:\s*(?:of|/)\s*\d{1,5})?|第\s*\d{1,5}\s*页)", re.I)
_NUMBER = re.compile(r"[·•.\-–—\[(]*\s*(\d{1,5}|[IVXLCDM]{1,8})\s*[·•.\-–—\])]*")
_ROMAN = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_NOTE = re.compile(r"^(?:[*†‡¹²³]|\[\d+\]|(?:footnote|note|注)\s*[:：])", re.I)
_ROTATIONS = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}


@dataclass
class MarginRow:
    kind: str
    x: float
    y: float
    text: str
    boxes: list[tuple[float, float, float, float]]
    size: float
    key: str
    number: int | None


def _page_number(value: str) -> int | None:
    if value.isdecimal():
        return int(value)
    if not _ROMAN.fullmatch(value):
        return None
    values = dict(zip("IVXLCDM", (1, 5, 10, 50, 100, 500, 1000)))
    digits = [values[char] for char in value]
    return sum(-digit if digit < following else digit
               for digit, following in zip(digits, digits[1:] + [0]))


def _candidates(page: pymupdf.Page) -> list[MarginRow]:
    lines = defaultdict(list)
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", []):
            direction = line["dir"]
            if max(abs(axis) for axis in direction) < .98:
                continue
            spans = [span for span in line["spans"] if span["text"].strip()]
            if spans:
                angle = _ROTATIONS[tuple(round(axis) for axis in direction)]
                baseline = max(spans, key=lambda span: len(span["text"].strip()))["origin"]
                lines[angle].append((baseline, line["bbox"], "".join(span["text"] for span in line["spans"])))
    candidates = []
    for angle, group in lines.items():
        width, height = page.cropbox.width, page.cropbox.height
        matrix = _upright_matrix(width, height, angle)
        if angle % 180:
            width, height = height, width
        rows = _edge_rows([((pymupdf.Point(origin) * matrix).y, tuple(pymupdf.Rect(box) * matrix), text)
                           for origin, box, text in group], width, height)
        inverse = ~matrix
        for row in rows:
            row.boxes = [tuple(pymupdf.Rect(box) * inverse) for box in row.boxes]
        candidates.extend(rows)
    return candidates


def _upright_matrix(width: float, height: float, angle: int) -> pymupdf.Matrix:
    matrix = pymupdf.Matrix(-angle)
    extent = pymupdf.Rect(0, 0, width, height) * matrix
    matrix.e, matrix.f = -extent.x0, -extent.y0
    return matrix


def ocr_edge_rows(tokens: list[dict], width: float, height: float) -> list[MarginRow]:
    lines = []
    for token in tokens:
        box = tuple(token["bbox"])
        if token["text"].strip():
            lines.append((box[3] - .15 * (box[3] - box[1]), box, token["text"]))
    return _edge_rows(lines, width, height)


def _edge_rows(lines: list[tuple], width: float, height: float) -> list[MarginRow]:
    rows = []
    for baseline, box, value in sorted(lines):
        if not rows or baseline - rows[-1][0] > 3:
            rows.append((baseline, []))
        rows[-1][1].append((box, value))

    result = []
    for i, (y, pieces) in enumerate(rows):
        if y <= height * .095 and i < 3 and i < len(rows) - 1:
            kind = "header"
        elif y >= height * .885 and len(rows) - 3 <= i and i > 0:
            kind = "footer"
        else:
            continue
        interior_y = rows[i + 1 if kind == "header" else i - 1][0]
        pieces.sort()
        text = " ".join(value.strip() for _, value in pieces)
        normalized = " ".join(unicodedata.normalize("NFKC", text).split())
        boxes = [box for box, _ in pieces]
        size = max(box[3] - box[1] for box in boxes)
        gap = abs(y - interior_y)
        outside_index = i - 1 if kind == "header" else i + 1
        if 0 <= outside_index < len(rows):
            outside_gap = abs(y - rows[outside_index][0])
            if outside_gap > size or gap < outside_gap * 1.5:
                continue
        if len(normalized) > 120 or gap < max(8, size * .55):
            continue
        label = _NUMBER.fullmatch("".join(normalized.upper().split()))
        number = _page_number(label[1]) if label else None
        if number is None and _NOTE.match(normalized):
            continue
        # A trailing counter after a separator can vary while the running text repeats.
        key = re.sub(r"(?<=[/|·:–—-])\s*\d{1,5}\s*$", " #", normalized.casefold())
        key = re.sub(r"\bpage\s*\d{1,5}(?:\s*(?:of|/)\s*\d{1,5})?", "page #", key)
        if _PAGE_LABEL.fullmatch(normalized):
            key = ""
        result.append(MarginRow(kind, boxes[0][0] / width, y / height, text, boxes, size, key, number))
    return result


def detect_margins(doc: pymupdf.Document) -> dict[int, list[MarginRow]]:
    return repeated_margins({number: _candidates(page) for number, page in enumerate(doc, 1)})


def detect_running_images(doc: pymupdf.Document) -> dict[int, list[tuple]]:
    """Match identical small bitmaps wholly inside the outer page margins."""
    groups = defaultdict(list)
    for number, page in enumerate(doc, 1):
        width, height = page.cropbox.width, page.cropbox.height
        bands = [(0, 0, width, height * .09), (0, height * .925, width, height)]
        for side, band in enumerate(bands):
            for block in page.get_text("dict", clip=band, flags=pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
                if block["type"] != 1:
                    continue
                box = pymupdf.Rect(block["bbox"])
                if box.width > width * .25 or box.height > height * .065:
                    continue
                digest = sha256(block["image"] + (block.get("mask") or b"")).digest()
                groups[(side, digest)].append((number, box))

    result = defaultdict(list)
    for matches in groups.values():
        # Adjacent or alternating pages mark a running element. An identical
        # inset or figure reused at another location is retained.
        for index, (number, box) in enumerate(matches):
            neighbors = matches[max(0, index - 4):index + 5]
            if any(0 < abs(number - other) <= 4 and abs(box.x0 - peer.x0) <= 8
                   and abs(box.y0 - peer.y0) <= 8 for other, peer in neighbors):
                result[number].append(tuple(box))
    return dict(result)


def orient_margin_boxes(boxes: list[tuple], width: float, height: float, angle: int) -> list[list[float]]:
    matrix = _upright_matrix(width, height, angle)
    return [list(pymupdf.Rect(box) * matrix) for box in boxes]


def repeated_margins(candidates: dict[int, list[MarginRow]]) -> dict[int, list[MarginRow]]:
    matches = defaultdict(list)
    for number, rows in candidates.items():
        for row in rows:
            key = (row.kind, row.number - number if row.number is not None else row.key)
            matches[key].append((number, row))

    result = {}
    for number, rows in candidates.items():
        omitted = []
        for row in rows:
            key = (row.kind, row.number - number if row.number is not None else row.key)
            if not row.key or any(
                    0 < abs(other - number) <= 4 and abs(peer.y - row.y) <= .018
                    and (row.number is not None or abs(peer.x - row.x) <= .025)
                    and peer.size * .75 <= row.size <= peer.size * 1.33
                    for other, peer in matches[key]):
                omitted.append(row)
        if omitted:
            result[number] = omitted
    return result


def margin_exclusions(chars: list[dict], rows: list[MarginRow], width: float, height: float,
                      rotation: int, table_boxes: list[list[float]]) -> tuple[set[int], list[dict]]:
    if not rows:
        return set(), []

    def center(char: dict) -> tuple[float, float]:
        x0, y0, x1, y1 = char["bbox"]
        return (x0 + x1) / 2, (y0 + y1) / 2

    matrix = _upright_matrix(width, height, rotation)
    table_rects = [pymupdf.Rect(box) for box in table_boxes]
    excluded, evidence = set(), []
    for row in rows:
        boxes = [pymupdf.Rect(box) * matrix for box in row.boxes]
        matched = [c for c in chars if any(center(c) in box for box in boxes)]
        if any(center(c) in table for table in table_rects for c in matched):
            continue
        actual = sorted(char for c in matched for char in c["text"] if not char.isspace())
        expected = sorted(char for char in row.text if not char.isspace())
        if matched and actual == expected:
            excluded.update(c["id"] for c in matched)
            evidence.append({"kind": row.kind, "text": row.text, "bboxes": [list(box) for box in boxes]})
    return excluded, evidence
