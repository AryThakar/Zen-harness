# SPDX-License-Identifier: Apache-2.0
"""Word documents and slide decks built from Markdown (kept from v1): write('report.docx', markdown) and
write('deck.pptx', markdown). A picture on a line of its own - ![caption](charts/sales.png) - is placed in them."""

from __future__ import annotations

import io
import re

from .core import ToolError

PICTURE = re.compile(r"^\s*!\[([^\]]*)\]\(\s*<?([^)>]+?)>?\s*\)\s*$")


def _missing_picture(ref: str) -> str:
    return f"[picture {ref} not found]"


# **bold**, *italic*, `code`, [words](address). A star with a space inside it, or a letter or digit outside it, is a
# star ("5 * 3 * 2" lost its own)
INLINE = re.compile(r"(\*\*(?=\S)[^*]+?(?<=\S)\*\*|(?<![\w*])\*(?=\S)[^*]+?(?<=\S)\*(?![\w*])|`[^`]+`"
                    r"|\[[^\]]+\]\([^()\s]+\))")
LINKED = re.compile(r"\[([^\]]+)\]\(([^()\s]+)\)")
FENCE = re.compile(r"\s*(```|~~~)")
MARKER = re.compile(r"^\s*(?:[-*+]|\d+[.)]|#{3,})\s+")  # a list's marker has a space after it: "-5%" and "3.5" are words


def markdown_docx(text: str, picture=lambda ref: None) -> bytes:
    """A Word document from Markdown: # headings, paragraphs, - and 1. lists, > quotes, ``` code, | tables |, **bold**,
    *italic*, `code`, [links](address), and a picture on a line of its own: ![caption](charts/sales.png) (``picture`` finds its file)."""
    from docx import Document
    from docx.shared import Inches
    doc = Document()
    lines = text.splitlines()
    i, list_id = 0, None  # list_id: the numbered list being written
    while i < len(lines):
        line = lines[i].rstrip()
        if FENCE.match(line):
            code, i = _fenced(lines, i)
            _code_block(doc.add_paragraph(), "\n".join(code))
            continue
        if line.lstrip().startswith("|"):
            rows, i = _table(lines, i)
            if rows:
                table = doc.add_table(rows=len(rows), cols=max(len(r) for r in rows))
                table.style = "Table Grid"
                for r, cells in enumerate(rows):
                    for c, cell in enumerate(cells):
                        _runs(table.cell(r, c).paragraphs[0], cell, bold=r == 0)
            continue
        heading = re.match(r"(#{1,4})\s+(.*)", line)
        bullet = re.match(r"\s*[-*+]\s+(.*)", line)
        number = re.match(r"\s*(\d+)[.)]\s+(.*)", line)
        quote = re.match(r"\s*>\s?(.*)", line)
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
            _runs(doc.add_heading("", level=len(heading[1])), heading[2].strip())
        elif bullet:
            _runs(doc.add_paragraph(style="List Bullet"), bullet[1])
        elif number:
            p = doc.add_paragraph(style="List Number")
            if list_id is None or int(number[1]) == 1:  # a new list counts from its own start, not on from the last one
                list_id = _new_list(doc, int(number[1]))
            _in_list(p, list_id)
            _runs(p, number[2])
        elif quote:
            if quote[1].strip():
                _runs(doc.add_paragraph(style="Quote"), quote[1].strip())
        elif re.fullmatch(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*", line):
            pass  # a line between parts: the headings part them here
        elif line.strip():
            _runs(doc.add_paragraph(), line.strip())
        i += 1
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _table(lines: list[str], i: int) -> tuple[list[list[str]], int]:
    """The rows of the | table | that starts at line i (its |---| line left out), and the line after it."""
    rows = []
    while i < len(lines) and lines[i].lstrip().startswith("|"):
        cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
        if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            rows.append(cells)
        i += 1
    return rows, i


def _fenced(lines: list[str], i: int) -> tuple[list[str], int]:
    """The code in the ``` block that opens at line i, and the line after it."""
    fence, code = FENCE.match(lines[i])[1], []
    i += 1
    while i < len(lines) and not lines[i].strip().startswith(fence):
        code.append(lines[i])
        i += 1
    return code, i + 1


def _code_block(paragraph, code: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    run = paragraph.add_run(code)
    run.font.name, run.font.size = "Consolas", Pt(9.5)
    shade = OxmlElement("w:shd")
    for key, value in (("val", "clear"), ("color", "auto"), ("fill", "F3F3F5")):
        shade.set(qn(f"w:{key}"), value)
    paragraph._p.get_or_add_pPr().append(shade)


def _new_list(doc, start: int) -> int:
    """A numbered list of its own, counting from ``start``: its id."""
    numbering = doc.part.numbering_part.element
    style = doc.styles["List Number"].element.pPr.numPr.numId.val
    num = numbering.add_num(numbering.num_having_numId(style).abstractNumId.val)
    num.add_lvlOverride(ilvl=0).add_startOverride(start)
    return num.numId


def _in_list(paragraph, list_id: int) -> None:
    place = paragraph._p.get_or_add_pPr().get_or_add_numPr()
    place.get_or_add_ilvl().val = 0
    place.get_or_add_numId().val = list_id


def markdown_pptx(text: str, picture=lambda ref: None) -> bytes:
    """A slide deck (16:9) from Markdown: each # (or ##) heading starts a slide with that title; its lines are
    its bullets (- or 1. or plain; indented ones a level down; **bold** kept), a | table | under them, ``` code as it is,
    a line that is only ![caption](photo.png) its picture (beside the bullets, or alone, large), a 'Notes:' line its
    speaker notes.
    A first slide with no more than one line under its heading is a title slide (that line its subtitle)."""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    slides, current = [], None
    lines, i = text.splitlines(), 0
    while i < len(lines):
        line = lines[i].rstrip()
        i += 1
        heading = re.match(r"#{1,2}\s+(.*)", line)
        if heading:
            current = _slide(heading[1].strip())
            slides.append(current)
            continue
        if not line.strip() or re.fullmatch(r"\s*(?:-{3,}|\*{3,})\s*", line):
            continue
        if current is None:  # text before any heading: a slide without a title
            current = _slide("")
            slides.append(current)
        if FENCE.match(line):
            code, i = _fenced(lines, i - 1)
            current["lines"] += [(CODE_LEVEL, c) for c in code]
            continue
        if line.lstrip().startswith("|"):
            rows, i = _table(lines, i - 1)
            current["table"] += rows
            continue
        image = PICTURE.match(line)
        if image:
            current["pictures"].append((image[1].strip(), image[2].strip()))
        elif re.match(r"\s*notes?:", line, re.I):
            current["notes"].append(line.split(":", 1)[1].strip())
        else:
            level = min(2, (len(line) - len(line.lstrip())) // 2)
            current["lines"].append((level, MARKER.sub("", line).strip()))
    if not slides:
        raise ToolError("The slides need content: start each slide with a # heading.", field="content")
    width, height = deck.slide_width, deck.slide_height
    for n, s in enumerate(slides):
        if n == 0 and len(s["lines"]) <= 1 and not s["pictures"] and not s["table"]:
            slide = deck.slides.add_slide(deck.slide_layouts[0])  # the title slide
            slide.shapes.title.text = _plain(s["title"])
            _place(slide.shapes.title, Inches(0.6), Inches(2.3), width - Inches(1.2), Inches(1.6))
            if s["lines"]:
                _place(slide.placeholders[1], Inches(0.6), Inches(4.1), width - Inches(1.2), Inches(1.2))
                slide.placeholders[1].text = _plain(s["lines"][0][1])
            else:
                slide.placeholders[1].element.getparent().remove(slide.placeholders[1].element)
        else:
            slide = deck.slides.add_slide(deck.slide_layouts[5])  # a title only: the rest placed here
            slide.shapes.title.text = _plain(s["title"])
            _place(slide.shapes.title, Inches(0.6), Inches(0.35), width - Inches(1.2), Inches(1.15))
            top, bottom, left = Inches(1.7), height - Inches(0.5), Inches(0.6)
            text_width = width - 2 * left if not s["pictures"] else (width - 2 * left) * 0.45 if s["lines"] or s["table"] else 0
            if s["lines"]:
                tall = bottom - top
                if s["table"]:  # the words above it, as tall as they are; the table under them
                    tall = min(tall // 2, Inches(0.42) * len(s["lines"]) + Inches(0.15))
                frame = slide.shapes.add_textbox(left, top, text_width, tall).text_frame
                frame.word_wrap = True
                for k, (level, words) in enumerate(s["lines"]):
                    p = frame.paragraphs[0] if k == 0 else frame.add_paragraph()
                    if level == CODE_LEVEL:
                        run = p.add_run()
                        run.text, run.font.name, run.font.size = words, "Consolas", Pt(16)
                        continue
                    p.level = level
                    _slide_runs(p, ("• " if level == 0 else "– ") + words)
                    for run in p.runs:
                        run.font.size = Pt(22 if level == 0 else 18)
            if s["table"]:
                at = top + (tall if s["lines"] else 0)
                _slide_table(slide, s["table"], left, at, text_width or (width - 2 * left) * 0.45, bottom - at)
            for k, (caption, ref) in enumerate(s["pictures"][:1]):  # one picture a slide: it should be readable
                path = picture(ref)
                box_left = left + text_width + (Inches(0.3) if text_width else 0)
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


CODE_LEVEL = -1  # a slide's line of code: no bullet, as written


def _place(shape, left, top, width, height) -> None:
    """The template's own places are a 4:3 slide's: on a wide one its titles stood left of the middle."""
    shape.left, shape.top, shape.width, shape.height = int(left), int(top), int(width), int(height)


def _slide(title: str) -> dict:
    return {"title": title, "lines": [], "table": [], "pictures": [], "notes": []}


def _slide_table(slide, rows: list[list[str]], left, top, width, room) -> None:
    """A table on a slide, its letters as large as its rows have room for."""
    from pptx.util import Inches, Pt
    columns = max(len(r) for r in rows)
    tall = min(Inches(0.45), int(room / len(rows)))
    size = Pt(16 if tall >= Inches(0.42) else 13 if tall >= Inches(0.33) else 10)
    table = slide.shapes.add_table(len(rows), columns, int(left), int(top), int(width), int(tall * len(rows))).table
    for r, cells in enumerate(rows):
        table.rows[r].height = int(tall)
        for c in range(columns):
            cell = table.cell(r, c)
            if size < Pt(16):
                cell.margin_top = cell.margin_bottom = Inches(0.02)
            p = cell.text_frame.paragraphs[0]
            _slide_runs(p, cells[c] if c < len(cells) else "")
            for run in p.runs:
                run.font.size = size


def _plain(text: str) -> str:
    """The words without their marks (a title carries no runs of its own)."""
    return "".join(LINKED.sub(r"\1", p) if LINKED.fullmatch(p) else p.strip("*`") if INLINE.fullmatch(p) else p
                   for p in INLINE.split(text) if p)


def _web(address: str) -> bool:
    return bool(re.match(r"(?:https?://|mailto:)", address, re.I))


def _add_link(paragraph, words: str, address: str) -> None:
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import RGBColor
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(address, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = paragraph.add_run(words)
    run.font.color.rgb, run.font.underline = RGBColor(0x05, 0x63, 0xC1), True
    link.append(run._r)
    paragraph._p.append(link)


def _runs(paragraph, text: str, bold: bool = False) -> None:
    for piece in INLINE.split(text):
        if not piece:
            continue
        linked = LINKED.fullmatch(piece)
        if linked and _web(linked[2]):
            _add_link(paragraph, linked[1], linked[2])
        elif linked:  # a file of the project: its words (the address means nothing outside Zen)
            paragraph.add_run(linked[1]).bold = bold or None
        elif piece.startswith("**") and piece.endswith("**"):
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
        linked = LINKED.fullmatch(piece)
        if linked:
            run.text = linked[1]
            if _web(linked[2]):
                run.hyperlink.address = linked[2]
        elif piece.startswith("**") and piece.endswith("**"):
            run.text, run.font.bold = piece[2:-2], True
        elif piece.startswith("*") and piece.endswith("*") and len(piece) > 2:
            run.text, run.font.italic = piece[1:-1], True
        elif piece.startswith("`") and piece.endswith("`"):
            run.text, run.font.name = piece[1:-1], "Consolas"
        else:
            run.text = piece
