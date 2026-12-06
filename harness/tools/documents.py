# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Word documents and slide decks built from Markdown (kept from v1): write('report.docx', markdown) and
write('deck.pptx', markdown). A picture on a line of its own - ![caption](charts/sales.png) - is placed in them."""

from __future__ import annotations

import io
import re

from .core import ToolError

PICTURE = re.compile(r"^\s*!\[([^\]]*)\]\(\s*<?([^)>]+?)>?\s*\)\s*$")


def _missing_picture(ref: str) -> str:
    return f"[picture {ref} not found]"


INLINE = re.compile(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)")


def markdown_docx(text: str, picture=lambda ref: None) -> bytes:
    """A Word document from Markdown: # headings, paragraphs, - and 1. lists, | tables |, **bold**,
    *italic*, `code`, and a picture on a line of its own: ![caption](charts/sales.png) (``picture`` finds its file)."""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if line.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    rows.append(cells)
                i += 1
            if rows:
                table = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                table.style = "Table Grid"
                for r, cells in enumerate(rows):
                    for c, cell in enumerate(cells):
                        _runs(table.cell(r, c).paragraphs[0], cell, bold=r == 0)
            continue
        heading = re.match(r"(#{1,4})\s+(.*)", line)
        bullet = re.match(r"\s*[-*+]\s+(.*)", line)
        number = re.match(r"\s*\d+[.)]\s+(.*)", line)
        image = PICTURE.match(line)
        if image:
            path = picture(image[2].strip())
            if path is None:
                _runs(doc.add_paragraph(), _missing_picture(image[2].strip()))
            else:
                doc.add_picture(str(path), width=Inches(6))
                if image[1].strip():
                    doc.add_paragraph(image[1].strip()).runs[0].italic = True
        elif heading:
            doc.add_heading(heading[2].strip(), level=len(heading[1]))
        elif bullet:
            _runs(doc.add_paragraph(style="List Bullet"), bullet[1])
        elif number:
            _runs(doc.add_paragraph(style="List Number"), number[1])
        elif line.strip():
            _runs(doc.add_paragraph(), line.strip())
        i += 1
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def markdown_pptx(text: str, picture=lambda ref: None) -> bytes:
    """A slide deck (16:9) from Markdown: each # (or ##) heading starts a slide with that title; its lines are
    its bullets (- or 1. or plain; indented ones a level down; **bold** kept), a line that is only
    ![caption](photo.png) its picture (beside the bullets, or alone, large), a 'Notes:' line its speaker notes.
    A first slide with no more than one line under its heading is a title slide (that line its subtitle)."""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    slides, current = [], None
    for raw in text.splitlines():
        line = raw.rstrip()
        heading = re.match(r"#{1,2}\s+(.*)", line)
        if heading:
            current = {"title": heading[1].strip(), "lines": [], "pictures": [], "notes": []}
            slides.append(current)
            continue
        if not line.strip() or re.fullmatch(r"\s*(?:-{3,}|\*{3,})\s*", line):
            continue
        if current is None:  # text before any heading: a slide without a title
            current = {"title": "", "lines": [], "pictures": [], "notes": []}
            slides.append(current)
        image = PICTURE.match(line)
        if image:
            current["pictures"].append((image[1].strip(), image[2].strip()))
        elif re.match(r"\s*notes?:", line, re.I):
            current["notes"].append(line.split(":", 1)[1].strip())
        else:
            level = min(2, (len(line) - len(line.lstrip())) // 2)
            current["lines"].append((level, re.sub(r"^\s*(?:[-*+]|\d+[.)]|#{3,})\s*", "", line)))
    if not slides:
        raise ToolError("The slides need content: start each slide with a # heading.", field="content")
    width, height = deck.slide_width, deck.slide_height
    for n, s in enumerate(slides):
        if n == 0 and len(s["lines"]) <= 1 and not s["pictures"]:
            slide = deck.slides.add_slide(deck.slide_layouts[0])  # the title slide
            slide.shapes.title.text = s["title"]
            if s["lines"]:
                slide.placeholders[1].text = s["lines"][0][1].replace("**", "")
            else:
                slide.placeholders[1].element.getparent().remove(slide.placeholders[1].element)
        else:
            slide = deck.slides.add_slide(deck.slide_layouts[5])  # a title only: the rest placed here
            slide.shapes.title.text = s["title"]
            top, bottom, left = Inches(1.7), height - Inches(0.5), Inches(0.6)
            text_width = width - 2 * left if not s["pictures"] else (width - 2 * left) * 0.45 if s["lines"] else 0
            if s["lines"]:
                frame = slide.shapes.add_textbox(left, top, text_width, bottom - top).text_frame
                frame.word_wrap = True
                for k, (level, words) in enumerate(s["lines"]):
                    p = frame.paragraphs[0] if k == 0 else frame.add_paragraph()
                    p.level = level
                    _slide_runs(p, ("• " if level == 0 else "– ") + words)
                    for run in p.runs:
                        run.font.size = Pt(22 if level == 0 else 18)
            for k, (caption, ref) in enumerate(s["pictures"][:1]):  # one picture a slide: it should be readable
                path = picture(ref)
                box_left = left + text_width + (Inches(0.3) if s["lines"] else 0)
                box_width, box_height = width - box_left - left, bottom - top - (Inches(0.5) if caption else 0)
                if path is None:
                    slide.shapes.add_textbox(box_left, top, box_width, Inches(1)).text_frame.text = _missing_picture(ref)
                    continue
                shape = slide.shapes.add_picture(str(path), box_left, top)
                scale = min(box_width / shape.width, box_height / shape.height)
                shape.width, shape.height = int(shape.width * scale), int(shape.height * scale)
                shape.left = int(box_left + (box_width - shape.width) / 2)
                if caption:
                    cap = slide.shapes.add_textbox(box_left, top + shape.height + Inches(0.1), box_width, Inches(0.4))
                    cap.text_frame.text = caption
                    cap.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
                    cap.text_frame.paragraphs[0].runs[0].font.italic = True
        if s["notes"]:
            slide.notes_slide.notes_text_frame.text = "\n".join(s["notes"])
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def _runs(paragraph, text: str, bold: bool = False) -> None:
    for piece in INLINE.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**"):
            paragraph.add_run(piece[2:-2]).bold = True
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            paragraph.add_run(piece[1:-1]).italic = True
        elif piece.startswith("`") and piece.endswith("`"):
            paragraph.add_run(piece[1:-1]).font.name = "Consolas"
        else:
            paragraph.add_run(piece).bold = bold or None


def _slide_runs(paragraph, text: str) -> None:
    """_runs for a slide's paragraph (python-pptx: a run gets its text after it is added; bold is on its font)."""
    for piece in INLINE.split(text):
        if not piece:
            continue
        run = paragraph.add_run()
        if piece.startswith("**") and piece.endswith("**"):
            run.text, run.font.bold = piece[2:-2], True
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            run.text, run.font.italic = piece[1:-1], True
        elif piece.startswith("`") and piece.endswith("`"):
            run.text, run.font.name = piece[1:-1], "Consolas"
        else:
            run.text = piece
