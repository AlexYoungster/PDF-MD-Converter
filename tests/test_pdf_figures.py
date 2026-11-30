import json
from pathlib import Path

import pymupdf
from PIL import Image

from document_converter.converter import convert_document
from document_converter.fidelity import Inspector, parse_markdown
from document_converter.pdf_figures import CAPTION


def test_chinese_reference_filter_retains_captions_starting_with_center():
    assert CAPTION.match("图5.3-20 中心孔柱塞")
    assert CAPTION.match("图8.1-65 中型货车用行星齿轮零件图")
    assert not CAPTION.match("图6.1-4 中的一对渐开线齿轮的啮合情况")
    assert not CAPTION.match("图5.5-35 中，取正号。")


def test_rendered_figures_keep_captions_and_source_order(tmp_path: Path):
    source = tmp_path / "art.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 48, 48), False)
    pix.set_rect(pix.irect, (70, 130, 85))
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=480)
        page.insert_text((30, 38), "The first image shows the original layout.")
        page.insert_image(pymupdf.Rect(95, 65, 305, 155), pixmap=pix)
        # The PDF text stream inserts captions in reverse order.
        page.insert_text((151, 370), "Figure 2. Vector drawing")
        page.insert_textbox((95, 160, 305, 200), "Figure 1. Diagram [A]\nsecond line",
                            align=pymupdf.TEXT_ALIGN_CENTER)
        page.insert_text((30, 220), "Figure 1 shows how the original is arranged.")
        page.draw_circle((200, 300), 42, color=(.2, .2, .3), fill=(.7, .7, .8))
        doc.save(source)

    renamed = source.with_name("Art samples (edition 2).pdf")
    source.rename(renamed)
    source = renamed
    result = convert_document(source, tmp_path / "converted")
    target = Path(result["markdown"])
    assert target.name == "Art samples (edition 2).md"
    markdown = target.read_text(encoding="utf-8")
    pages, _ = parse_markdown(markdown)
    assert [alt for _, alt, _ in pages[0].figures] == ["Figure 1. Diagram [A] second line", "Figure 2. Vector drawing"]
    assert "Figure 1 shows how the original is arranged." in markdown
    assert "Figure 2. Vector drawing" not in markdown.splitlines()
    record = json.loads((Path(result["assets"]) / "structure.jsonl").read_text(encoding="utf-8"))
    for figure in record["figures"]:
        clip = pymupdf.Rect(figure["clip"])
        assert clip.contains(pymupdf.Rect(figure["caption_bbox"]))
        assert clip.y1 > figure["bbox"][3]
    inspector = Inspector(source, target, tmp_path / "review")
    report = inspector.run(ocr="none", verify_images=True, evidence_limit=0)
    assert len(record["figures"]) == report["image_checks"] == 2
    assert not report["severity_counts"].get("error"), inspector.findings

    stored = target.parent / record["figures"][0]["image"]
    with Image.open(stored) as image:
        damaged = image.convert("RGB")
    damaged.putpixel((0, 0), (255, 0, 255))
    damaged.save(stored)
    inspector = Inspector(source, target, tmp_path / "review-damaged")
    inspector.run(ocr="none", verify_images=True, evidence_limit=0)
    assert any(item["kind"] == "figure_image_difference" for item in inspector.findings)


def test_repeated_margin_bitmap_is_omitted_and_source_image_coverage_is_checked(tmp_path: Path):
    source = tmp_path / "margins.pdf"
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 120, 20), False)
    pix.set_rect(pix.irect, (70, 130, 85))
    with pymupdf.open() as doc:
        for number in range(2):
            page = doc.new_page(width=400, height=480)
            page.insert_text((30, 38), "The body includes a bitmap that also appears in the margin.")
            page.insert_image(pymupdf.Rect(180, 460, 252, 472), pixmap=pix)
            if number == 1:
                page.insert_image(pymupdf.Rect(100, 120, 220, 140), pixmap=pix)
        doc.save(source)
    result = convert_document(source, tmp_path / "out.md")
    target = Path(result["markdown"])
    markdown = target.read_text(encoding="utf-8")
    pages, _ = parse_markdown(markdown)
    assert not pages[0].figures and len(pages[1].figures) == 1
    inspector = Inspector(source, target, tmp_path / "review")
    summary = inspector.run(ocr="none", verify_images=True, evidence_limit=0)
    assert summary["uncovered_source_images"] == 0
    target.write_text("\n".join(line for line in markdown.splitlines() if not line.startswith("![")),
                      encoding="utf-8")
    checker = Inspector(source, target, tmp_path / "review-missing")
    checker.run(ocr="none", verify_images=False, evidence_limit=0)
    assert any(item["kind"] == "source_image_not_covered" for item in checker.findings)


def test_drawn_grid_with_figure_caption_is_exported_and_bitmap_rule_is_ignored(tmp_path: Path):
    source = tmp_path / "diagram.pdf"
    stripe = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 150, 3), False)
    stripe.set_rect(stripe.irect, (100, 100, 100))
    with pymupdf.open() as doc:
        page = doc.new_page(width=400, height=480)
        page.insert_image(pymupdf.Rect(75, 42, 325, 43), pixmap=stripe, keep_proportion=False)
        for x in (75, 200, 325):
            page.draw_line((x, 100), (x, 210))
        for y in (100, 145, 210):
            page.draw_line((75, y), (325, y))
        page.insert_text((115, 130), "Input")
        page.insert_text((225, 130), "Output")
        page.insert_text((156, 225), "Figure 1. Logic grid")
        page.insert_text((35, 310), "The paragraph after the diagram stays readable.")
        doc.save(source)

    result = convert_document(source, tmp_path / "out.md")
    markdown = Path(result["markdown"])
    pages, _ = parse_markdown(markdown.read_text(encoding="utf-8"))
    assert [alt for _, alt, _ in pages[0].figures] == ["Figure 1. Logic grid"]
    report = Inspector(source, markdown, tmp_path / "review").run(
        ocr="none", verify_images=True, evidence_limit=0)
    assert report["image_checks"] == 2
    assert report["uncovered_source_images"] == 0
    assert not report["severity_counts"].get("error")
