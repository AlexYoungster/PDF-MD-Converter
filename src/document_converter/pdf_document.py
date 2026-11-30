"""Page-ordered Markdown composition and character-conservation audit."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
import re
import shutil
import sys
from typing import Callable

import pymupdf

from .page_margins import (detect_margins, detect_running_images, margin_exclusions,
                           ocr_edge_rows, orient_margin_boxes, repeated_margins)
from .page_markers import page_marker
from .pdf_figures import extract_figures, figure_markdown
from .printed_toc import link_page_continuation, render_html as render_contents
from .pdf_tables import REVISION, body_blocks, characters, content_rotation, editable_table, extract_tables
from .body_script_layout import body_html


def _heading(text: str) -> str:
    """Promote only explicit, short headings printed on the page."""
    if len(text) > 100 or "\n" in text or re.search(r"[.…·]{3}|[。；;]", text):
        return text
    if re.match(r"^第\s*[一二三四五六七八九十百千零〇\d]+\s*章\s+.+\s+\d{1,4}$", text):
        return text
    match = re.match(r"^第\s*[一二三四五六七八九十百千零〇\d]+\s*([卷篇章节])\s*\S", text)
    if match:
        level = {"卷": 2, "篇": 2, "章": 3, "节": 4}[match[1]]
        return "#" * level + " " + text
    if re.match(r"^\d+(?:\.\d+)+\s+\S", text) or re.match(
            r"^\d+\.\s*[\u4e00-\u9fff][^。；;]{0,40}$", text):
        return "#### " + text
    return text


def _edge_prose(item: tuple, height: float, *, opening: bool) -> dict | None:
    _, _, kind, block = item
    flow = block.get("page_flow") if kind == "body" else None
    if not flow or block.get("scripts"):
        return None
    text = block["text"]
    if len(text) < 12 or text.startswith(("#", "<", ">", "|", "!", "[", "-", "*", "`")) or re.match(
            r"^(?:图|表)\s*\d|^(?:注|note|footnote)\s*[:：]", text, re.I):
        return None
    if opening:
        if block["y"] > height * .22 or flow["first_x"] - flow["left_edge"] > flow["size"] * .6:
            return None
    else:
        if (flow["last_y"] < height * .79
                or flow["right_edge"] - flow["last_right"] > flow["size"] * 2
                or re.search(r'[.!?。！？；;…:：]["\'”’）)】]*$', text)):
            return None
    return {"text": text, "size": flow["size"]}


def _continuation_space(previous: dict, following: dict) -> str | None:
    left, right = previous["text"], following["text"]
    if not .8 <= following["size"] / previous["size"] <= 1.25:
        return None
    if right[0].isascii() and right[0].isupper() and left[-1] not in ",，、":
        return None
    # A sentence split across pages should read the same with and without the page anchor.
    return " " if left[-1].isascii() and right[0].isascii() and left[-1] != "-" else ""


def convert_pdf(source: Path, stage: Path, asset_name: str, *, copy_source: bool,
                render_pages: bool, render_dpi: int, ocr_mode: str, ocr_dpi: int,
                slug: Callable, sha256: Callable, ocr: Callable) -> tuple[str, dict]:
    try:
        doc = pymupdf.open(source)
    except Exception as exc:
        raise RuntimeError(f"无法打开 PDF：{exc}") from exc
    with doc:
        if doc.is_encrypted and doc.needs_pass:
            raise RuntimeError("PDF 已加密；请先提供可访问的副本。")
        if not len(doc):
            raise RuntimeError("PDF 不包含页面。")
        assets = stage / asset_name
        assets.mkdir(parents=True, exist_ok=True)
        source_link = None
        if copy_source:
            copied = assets / ("source_" + slug(source.name))
            shutil.copy2(source, copied)
            source_link = f"{asset_name}/{copied.name}"
        output = [f"# {source.stem}"]
        issues, low_text, ocr_pages, page_images, char_counts = [], [], [], [], []
        summaries, conservation, rotations, contents_pages = [], [], [], []
        figure_count = captioned_figures = 0
        margins = detect_margins(doc)
        running_images = detect_running_images(doc)
        ocr_results, ocr_margins = {}, {}
        previous_prose = None
        joined_pages = []
        pending_contents = None
        contents_offset = None
        structure_path = assets / "structure.jsonl"
        with structure_path.open("w", encoding="utf-8", newline="\n") as structure:
            for page_number, original in enumerate(doc, 1):
                page_output = []
                chars = characters(original)
                rotation = content_rotation(chars)
                shadow = None
                page = original
                try:
                    if rotation or original.rotation:
                        # Remove metadata rotation first, then orient dominant
                        # sideways text. All following geometry shares one space.
                        shadow = pymupdf.open()
                        width, height = original.cropbox.width, original.cropbox.height
                        page = shadow.new_page(width=height if rotation % 180 else width,
                                               height=width if rotation % 180 else height)
                        saved_rotation = original.rotation
                        original.set_rotation(0)
                        try:
                            page.show_pdf_page(page.rect, doc, page_number - 1, rotate=rotation)
                        finally:
                            original.set_rotation(saved_rotation)
                        chars = characters(page)
                        rotations.append({"pdf_page": page_number, "content_rotation_ccw": rotation,
                                          "source_metadata_rotation": saved_rotation})
                    nonspace_ids = {c["id"] for c in chars if c["text"].strip()}
                    char_count = len(nonspace_ids)
                    char_counts.append(char_count)
                    tables, table_issues = extract_tables(page, chars, assets, asset_name, page_number)
                    table_boxes = [table["bbox"] for table in tables]
                    margin_ids, margin_evidence = margin_exclusions(
                        chars, margins.get(page_number, []), original.cropbox.width, original.cropbox.height,
                        rotation, table_boxes)
                    retained_count = len(nonspace_ids - margin_ids)
                    if retained_count < 40:
                        low_text.append(page_number)
                    for table in tables:
                        table['numeric_fraction_count'] = sum(f.get('kind') == 'numeric_fraction' for c in table['cells'] for f in c.get('fractions', []))
                        table['symbolic_fraction_count'] = sum(f.get('kind') == 'symbolic_fraction' for c in table['cells'] for f in c.get('fractions', []))
                        table['mixed_number_count'] = sum('whole' in f for c in table['cells'] for f in c.get('fractions', []))
                    issues.extend(table_issues)
                    excluded = {i for table in tables for cell in table["cells"] for i in cell["character_ids"]}
                    blocks = body_blocks(chars, excluded | margin_ids, table_boxes)
                    running = orient_margin_boxes(running_images.get(page_number, []),
                                                   original.cropbox.width, original.cropbox.height, rotation)
                    figures, matched, omitted_images = extract_figures(
                        page, chars, blocks, table_boxes, margin_evidence, running, assets, asset_name, page_number)
                    figure_count += len(figures)
                    captioned_figures += len(matched)
                    for index, block in enumerate(blocks):
                        if block.get("figure_caption") and index not in matched:
                            issues.append(f'page {page_number}: unmatched figure caption ({block["text"]})')
                    # A page image preserves sparse or scanned pages when no
                    # individual artwork could be identified.
                    if render_pages or retained_count < 40 and not figures:
                        folder = assets / "pages"
                        folder.mkdir(exist_ok=True)
                        image_file = folder / f"page-{page_number:05}.jpg"
                        pix = page.get_pixmap(dpi=render_dpi, alpha=False)
                        image_file.write_bytes(pix.tobytes("jpeg", jpg_quality=90))
                        relpath = f"{asset_name}/pages/{image_file.name}"
                        page_output.append(f"![PDF 第 {page_number} 页原页图]({relpath})")
                        page_images.append(relpath)
                    contents = [b['toc'] for b in blocks if b.get('toc')]
                    if pending_contents is not None:
                        if contents:
                            prior = pending_contents['printed_contents'][0]
                            link_page_continuation(prior, contents[0], page_number - 1)
                            output[contents_offset] = render_contents(prior)
                        issues.extend(f'page {page_number - 1}: contents review ({r["reason"]})'
                                      for r in pending_contents['printed_contents'][0]['reviews'])
                        structure.write(json.dumps(pending_contents, ensure_ascii=False) + "\n")
                        pending_contents = None
                    if contents:
                        contents_pages.append({'pdf_page': page_number,
                                               'entries': sum(len(t['entries']) for t in contents),
                                               'columns': max(t['columns'] for t in contents)})
                    body_ids = {i for block in blocks for i in block["character_ids"]}
                    assignments = Counter(i for block in blocks for i in block["character_ids"])
                    assignments.update(i for table in tables for cell in table["cells"]
                                       for i in cell["character_ids"])
                    missing = nonspace_ids - body_ids - excluded - margin_ids
                    if missing:
                        # Preserve unusual control/whitespace-only blocks as
                        # explicit source text instead of silently discarding.
                        page_output.append("".join(c["text"] for c in chars if c["id"] in missing))
                        body_ids.update(missing)
                        issues.append(f"page {page_number}: {len(missing)} characters retained in fallback text")
                    record = {"pdf_page": page_number, "native_characters": char_count,
                              "body_characters": len(body_ids & nonspace_ids),
                              "table_characters": len(excluded & nonspace_ids),
                              "omitted_margin_characters": len(margin_ids & nonspace_ids),
                              "missing_characters": len(nonspace_ids - body_ids - excluded - margin_ids),
                              "duplicated_characters": sum(max(0, assignments[i] - 1) for i in nonspace_ids)}
                    if record["missing_characters"] or record["duplicated_characters"]:
                        raise RuntimeError(f"page {page_number}: character conservation failed")
                    conservation.append(record)
                    items = [(block["y"], block["x"], "body", block)
                             for index, block in enumerate(blocks) if index not in matched]
                    items.extend((table["bbox"][1], table["bbox"][0], "table", table) for table in tables)
                    items.extend((figure["sort_y"], figure["bbox"][0], "figure", figure) for figure in figures)
                    ordered = sorted(items, key=lambda item: (item[0], item[1]))
                    opening = _edge_prose(ordered[0], page.rect.height, opening=True) if ordered and not page_output else None
                    space = _continuation_space(previous_prose, opening) if previous_prose and opening else None
                    marker = page_marker(page_number, inline=space is not None)
                    for _, _, kind, item in ordered:
                        if kind == "body":
                            text = item["text"].replace("\x00", "�")
                            page_output.append(body_html(item | {'text': text}, _heading))
                        elif kind == "figure":
                            page_output.append(figure_markdown(item))
                        else:
                            summary = ("展开保留的原表文字（网格不确定，未推断行列）" if item.get("fallback") else
                                       f'展开表格文本（{item["rows"]} 行 × {item["columns"]} 列，保留合并单元格）')
                            page_output.append("\n".join([f'<!-- TABLE:{item["id"]} -->',
                                               f'![完整表格 · PDF 第 {page_number} 页]({item["image"]})', "",
                                               "<details>", f"<summary>{summary}</summary>",
                                               "", editable_table(item), "", "</details>"]))
                            if item.get("original_image"):
                                page_output.append(f'[对照补线前原表]({item["original_image"]})')
                    if space is None:
                        output.append(marker)
                    else:
                        output[-1] += space + marker + page_output[0]
                        page_output = page_output[1:]
                        joined_pages.append(page_number)
                    if contents:
                        contents_offset = len(output) + next(i for i, part in enumerate(page_output)
                                                              if part.startswith('<!-- PRINTED_TOC -->'))
                    output.extend(page_output)
                    previous_prose = _edge_prose(ordered[-1], page.rect.height, opening=False) if ordered else None
                    if ocr_mode == "all" or ocr_mode == "auto" and retained_count < 80:
                        tokens, error = ocr(doc, page_number, ocr_dpi)
                        if error:
                            issues.append(error)
                        if tokens:
                            ocr_results[page_number] = len(output), tokens
                            ocr_margins[page_number] = ocr_edge_rows(tokens, original.rect.width, original.rect.height)
                            output.append("")
                            previous_prose = None
                    for table in tables:
                        summaries.append({key: value for key, value in table.items()
                                          if key not in {"cells", "x_boundaries", "y_boundaries", "inferred_rules"}} |
                                         {"inferred_rule_count": len(table["inferred_rules"])})
                    # Character identities are page-local and unnecessary in
                    # the persisted editable cell model after conservation.
                    serialized = [{key: value for key, value in table.items() if key != "cells"} |
                                  {"cells": [{key: value for key, value in cell.items() if key != "character_ids"}
                                             for cell in table["cells"]]} for table in tables]
                    page_record = record | {"tables": serialized,
                                    "figures": figures,
                                    "omitted_margin_images": omitted_images,
                                    "omitted_margins": margin_evidence,
                                    'printed_contents': contents,
                                    'body_scripts': [{k: b[k] for k in ('body_id', 'character_ids', 'scripts', 'linear_text', 'text')}
                                                     for index, b in enumerate(blocks) if b.get('scripts') and index not in matched],
                                    'body_script_reviews': [b['script_reviews'] for b in blocks if b.get('script_reviews')],
                                    "coordinate_space": {"width": page.rect.width, "height": page.rect.height,
                                                         "content_rotation_ccw": rotation}}
                    if contents:
                        pending_contents = page_record
                    else:
                        structure.write(json.dumps(page_record, ensure_ascii=False) + "\n")
                finally:
                    if shadow is not None:
                        shadow.close()
                if page_number % 50 == 0 or page_number == len(doc):
                    print(f"doc2md: {page_number}/{len(doc)} pages; {len(summaries)} tables", file=sys.stderr, flush=True)
            if pending_contents is not None:
                issues.extend(f'page {pending_contents["pdf_page"]}: contents review ({r["reason"]})'
                              for r in pending_contents['printed_contents'][0]['reviews'])
                structure.write(json.dumps(pending_contents, ensure_ascii=False) + "\n")
        filtered_ocr = repeated_margins(ocr_margins)
        for number, (index, tokens) in ocr_results.items():
            boxes = {box for row in filtered_ocr.get(number, []) for box in row.boxes}
            values = [t["text"] for t in tokens if tuple(t["bbox"]) not in boxes]
            if values:
                ocr_pages.append(number)
                output[index] = ("<details>\n<summary>OCR 候选文本（需对照原页）</summary>\n\n"
                                 + "\n\n".join(values) + "\n\n</details>")
        repaired = sum(t["inferred_rule_count"] > 0 for t in summaries)
        audit = {"source": source.name, "sha256": sha256(source), "format": "pdf", "pdf_pages": len(doc),
                 "extracted_chars_by_page": char_counts, "toc_entries": 0, "bookmarks_extracted": False,
                 "printed_contents_pages": contents_pages,
                 "printed_contents_entries": sum(t['entries'] for t in contents_pages),
                 "tables": len(summaries), "table_details": summaries, "repaired_tables": repaired,
                 "merged_cells": sum(t["merged_cells"] for t in summaries),
                 "rendered_page_images": len(page_images), "low_text_pages_lt_40_chars": low_text,
                 "figures": figure_count, "captioned_figures": captioned_figures,
                 "ocr_pages": ocr_pages, "issues": issues, "source_asset": source_link,
                 "copy_source": copy_source, "ocr_mode": ocr_mode, "normalized_pages": rotations,
                 "character_conservation": conservation, "structure_asset": f"{asset_name}/structure.jsonl",
                 "margin_filter": "repeated_edge_text_and_page_numbers",
                 "omitted_margin_characters": sum(p["omitted_margin_characters"] for p in conservation),
                 "joined_page_boundaries": joined_pages,
                 "extraction_model": f"PyMuPDF original glyphs + rectangular cells and spans; {REVISION}",
                 "body_reconstruction": {"physical_lines": True, "native_mixed_font_order": True,
                                         "paragraph_reflow": True, "table_barriers": True,
                                         "printed_contents_detection": True,
                                         "printed_contents_spatial_pairing": True,
                                         "printed_contents_hierarchy": True},
                 "fraction_reconstruction": {"numeric_fractions": sum(t.get('numeric_fraction_count', 0) for t in summaries),
                                             "symbolic_fractions": sum(t.get('symbolic_fraction_count', 0) for t in summaries),
                                             "mixed_numbers": sum(t.get('mixed_number_count', 0) for t in summaries),
                                             "requires_vector_bar": True, "atomic_row_boundaries": True,
                                             "notation": "explicit_parenthesized_ratio_with_source_geometry",
                                             "derived_punctuation_separate_from_source_glyphs": True},
                 "limitations": ["Character conservation covers the PDF text layer, not OCR correctness or reading order.",
                                 "Inferred row rules are conservative; visually ambiguous cells retain original geometry.",
                                 "Table visuals preserve formula/graphic layout; editable text may not encode it."]}
        markdown = "\n\n".join(part for part in output if part).rstrip() + "\n"
        return markdown, audit
