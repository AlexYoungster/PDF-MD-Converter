"""Locate PDF artwork and render it with its printed caption."""
from __future__ import annotations

from collections import defaultdict
import html
from pathlib import Path
import re

import pymupdf


CAPTION = re.compile(
    r"^\s*(?:[图圖図]\s*|fig(?:ure)?\.?\s+)"
    r"(?P<number>\d+[\dOo]*(?:\s*[-‐–－.．]\s*[\dOo]+)*[a-z]?)"
    r"(?![\w.]*\d)(?:\s+|\s*[:：、.]\s*|(?=[\u3400-\u9fff（(])|$)"
    r"(?!\s*(?:所示|显示|给出|可见|分别为|中[的，：、所]|[是的和仅]|[、，。）；]|shows?\b|illustrates?\b))", re.I)
FIGURE = re.compile(
    r"(?m)^<!-- FIGURE:([^>\s]+) -->\r?\n!\[([^\]\n]*)\]\(([^\n]+?)\)[ \t]*\r?$")


def _covered(box: pymupdf.Rect, containers: list[pymupdf.Rect]) -> bool:
    return any((box & other).get_area() >= box.get_area() * .98 for other in containers)


def _table_grid(box: pymupdf.Rect, tables: list[pymupdf.Rect]) -> bool:
    # A detected table can omit empty outer columns or split a continuous grid.
    sections = sorted((box & table for table in tables), key=lambda rect: rect.y0)
    covered, end = 0.0, box.y0
    for rect in sections:
        if rect.width >= box.width * .55:
            covered += max(0, rect.y1 - max(end, rect.y0))
            end = max(end, rect.y1)
    return covered >= box.height * .94


def is_bitmap_rule(box: pymupdf.Rect, width: int, height: int) -> bool:
    """A very thin, straight image strip used as a printed rule."""
    return (min(width, height) <= 8 and min(box.width, box.height) <= 2
            and max(box.width, box.height) >= 16
            and max(box.width, box.height) >= min(box.width, box.height) * 25)


def _artwork(page: pymupdf.Page, table_boxes: list[list[float]], margin_boxes: list[list[float]],
             running_images: list[list[float]]) -> tuple[list[pymupdf.Rect], list[list[float]]]:
    tables = [pymupdf.Rect(box) for box in table_boxes]
    margins = [pymupdf.Rect(box) for box in margin_boxes]
    running = [pymupdf.Rect(box) for box in running_images]
    width, height = page.rect.width, page.rect.height

    def margin_art(box: pymupdf.Rect) -> bool:
        if box.width > width * .12 or box.height > height * .065:
            return False
        return any(
            min(abs(box.y0 - margin.y1), abs(margin.y0 - box.y1)) <= 24
            and max(0, margin.x0 - box.x1, box.x0 - margin.x1) <= 32
            for margin in margins
        )

    rasters = []
    omitted = []
    for item in page.get_image_info():
        box = pymupdf.Rect(item["bbox"]) & page.rect
        if box.is_empty or _covered(box, tables):
            continue
        if is_bitmap_rule(box, item["width"], item["height"]):
            continue
        if _covered(box, running) or margin_art(box):
            omitted.append(list(box))
            continue
        rasters.append(box)

    # Remove rules, table grids and paths already represented by rasters.
    # Thin strokes inside a drawing still participate in vector clustering.
    drawings = page.get_drawings()
    render_tables = [table + (-2, -2, 2, 2) for table in tables]
    outside = [p for p in drawings
               if not _covered(pymupdf.Rect(p["rect"]) + (-.25, -.25, .25, .25), render_tables + rasters)]
    vectors = [box for box in page.cluster_drawings(drawings=outside, x_tolerance=7, y_tolerance=7)
               if box.width >= 12 and box.height >= 12 and not _covered(box, tables + rasters)
               and not _table_grid(box, tables) and not margin_art(box)]
    # Overpainted image masks, tiles and overlapping vector content are one
    # rendered region. A shared caption can also bind separated panels below.
    regions = []
    for box in sorted(rasters + vectors, key=lambda r: (r.y0, r.x0)):
        peers = [prior for prior in regions
                 if (prior & box).get_area() >= min(prior.get_area(), box.get_area()) * .2]
        for prior in peers:
            box |= prior
            regions.remove(prior)
        regions.append(box)
    return regions, omitted


def _caption_geometry(block: dict, char_by_id: dict[int, dict]) -> tuple[pymupdf.Rect, float, int]:
    glyphs = [char_by_id[i] for i in block["character_ids"] if char_by_id[i]["text"].strip()]
    box = pymupdf.Rect(glyphs[0]["bbox"])
    for char in glyphs[1:]:
        box |= pymupdf.Rect(char["bbox"])
    dx, dy = glyphs[0]["direction"]
    turn = {(0, -1): 90, (0, 1): -90, (-1, 0): 180}.get((round(dx), round(dy)), 0)
    return box, glyphs[0]["size"], turn


def _pair_score(art: pymupdf.Rect, caption: pymupdf.Rect, em: float, turn: int,
                barriers: list[pymupdf.Rect]) -> float | None:
    matrix = pymupdf.Matrix(turn)
    art, caption = art * matrix, caption * matrix
    # The caption's center should align with the region or its panel group.
    x = (caption.x0 + caption.x1) / 2
    offset = max(0, art.x0 - x, x - art.x1)
    if offset > max(em * 3, art.width * .30):
        return None
    gap = max(0, caption.y0 - art.y1, art.y0 - caption.y1)
    if gap > max(36, em * 4.5):
        return None
    if art.y0 + em < caption.y0 and caption.y1 < art.y1 - em:
        return None
    # A table or another illustration between the two breaks the pairing.
    top = min(art.y1, caption.y1)
    bottom = max(art.y0, caption.y0)
    if top < bottom:
        bridge = pymupdf.Rect(x - em, top, x + em, bottom)
        if any(((other * matrix) & bridge).get_area() > bridge.get_area() * .25
               for other in barriers):
            return None
    return gap + offset * 1.5 + (em if art.y0 >= caption.y0 else 0)


def extract_figures(page: pymupdf.Page, chars: list[dict], blocks: list[dict],
                    table_boxes: list[list[float]], omitted_margins: list[dict], running_images: list[list[float]],
                    assets: Path, asset_name: str, page_number: int) -> tuple[list[dict], set[int], list[list[float]]]:
    margin_boxes = [box for row in omitted_margins for box in row["bboxes"]]
    artwork, omitted = _artwork(page, table_boxes, margin_boxes, running_images)
    char_by_id = {char["id"]: char for char in chars}
    captions = [(i, *_caption_geometry(block, char_by_id)) for i, block in enumerate(blocks)
                if block.get("figure_caption") and block["character_ids"]]
    tables = [pymupdf.Rect(box) for box in table_boxes]
    attached = defaultdict(list)
    for i, art in enumerate(artwork):
        obstacles = tables + artwork[:i] + artwork[i + 1:]
        choices = [(score, j) for j, (_, box, size, turn) in enumerate(captions)
                   if (score := _pair_score(art, box, size, turn, obstacles)) is not None]
        attached[min(choices)[1] if choices else len(captions) + i].append(art)

    # Diagram grids can also satisfy the table detector. A printed caption
    # directly below such a region identifies the view to reproduce with it.
    for key, (_, box, size, turn) in enumerate(captions):
        if key in attached:
            continue
        upright = pymupdf.Matrix(turn)
        label = box * upright
        choices = []
        for table in tables:
            region = table * upright
            gap = label.y0 - region.y1
            if not -size * .6 <= gap <= size * 1.45:
                continue
            score = _pair_score(table, box, size, turn, artwork)
            if score is not None:
                choices.append((score, table))
        if choices:
            attached[key].append(min(choices, key=lambda choice: choice[0])[1])

    if not attached:
        return [], set(), omitted

    items = []
    for key, parts in attached.items():
        clip = pymupdf.Rect(parts[0])
        for part in parts[1:]:
            clip |= part
        item = {"bbox": list(clip), "source_regions": [list(part) for part in parts], "rotation": 0}
        if key < len(captions):
            index, box, _, turn = captions[key]
            block = blocks[index]
            clip |= box
            item.update(caption=block["text"], caption_bbox=list(box),
                        caption_character_ids=block["character_ids"], rotation=turn, block_index=index)
        item["clip"] = list((clip + (-2, -2, 2, 2)) & page.rect)
        items.append(item)

    folder = assets / "figures"
    folder.mkdir(exist_ok=True)
    items.sort(key=lambda item: (item["bbox"][1], item["bbox"][0]))
    for index, item in enumerate(items):
        x0, y0, x1, y1 = item["bbox"]
        peers = [other for other in items[:index]
                 if other["bbox"][1] >= y0 - min(10, (y1 - y0) * .10)
                 and (other["bbox"][2] <= x0 or other["bbox"][0] >= x1)]
        item["sort_y"] = min([y0, *(other["sort_y"] for other in peers)])
    items.sort(key=lambda item: (item["sort_y"], item["bbox"][0]))
    matched = set()
    for i, item in enumerate(items, 1):
        ident = f"p{page_number:05}-f{i:02}"
        dpi = 240
        matrix = pymupdf.Matrix(dpi / 72, dpi / 72).prerotate(item["rotation"])
        image = page.get_pixmap(matrix=matrix, clip=pymupdf.Rect(item["clip"]), alpha=False)
        image.set_dpi(dpi, dpi)
        image.save(folder / f"{ident}.png")
        item.update(id=ident, image=f"{asset_name}/figures/{ident}.png", image_dpi=dpi)
        if "block_index" in item:
            matched.add(item.pop("block_index"))
    return items, matched, omitted


def figure_markdown(figure: dict) -> str:
    alt = html.escape(figure.get("caption", "原页插图"), quote=False)
    alt = alt.replace("[", "&#91;").replace("]", "&#93;").replace("\\", "&#92;")
    return f'<!-- FIGURE:{figure["id"]} -->\n![{alt}]({figure["image"]})'
