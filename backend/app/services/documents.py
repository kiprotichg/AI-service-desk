"""Turn text into downloadable documents: PDF, Word, Excel, Markdown and plain text.

Used three ways:
  * the Download button under an answer (export_text),
  * a file the AI makes when asked ("send this as a PDF"; requested_format), and
  * converting an uploaded file to another format (convert_upload).

Answers are plain text or light Markdown, so text is first split into blocks
(headings, paragraphs, bullet and numbered lists, tables, code) and each format
draws those blocks its own way.
"""
import csv
import io
import json
import logging
import os
import re
from dataclasses import dataclass

# fpdf2 and fontTools log every character a font lacks; that's noise in the server log.
for _noisy in ("fpdf", "fontTools"):
    logging.getLogger(_noisy).setLevel(logging.ERROR)

FORMATS = {
    "pdf": ("application/pdf", ".pdf", "PDF"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             ".docx", "Word"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx",
             "Excel"),
    "md": ("text/markdown", ".md", "Markdown"),
    "txt": ("text/plain", ".txt", "Text"),
}
MAX_TEXT = 200_000   # characters; far more than any answer


class DocumentError(ValueError):
    """Something the user should be told (unknown format, unreadable file)."""


@dataclass
class Document:
    data: bytes
    mime_type: str
    filename: str


# ------------------------------------------------------------------ parsing
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"^\s*[-*•]\s+(.*)$")
_NUMBER = re.compile(r"^\s*(\d{1,3})[.)]\s+(.*)$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
# A short line ending in a colon on its own ("Steps:") reads as a heading in plain text.
_LABEL = re.compile(r"^[^\s].{0,70}:$")


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def parse_blocks(text):
    """Split text into (kind, value) blocks. Kinds: heading (level, text), para,
    bullets, numbers (lists of str), table (list of rows), code (str)."""
    lines = (text or "").replace("\r\n", "\n").split("\n")
    blocks, para = [], []

    def flush():
        if para:
            blocks.append(("para", " ".join(s.strip() for s in para)))
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            flush()
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            blocks.append(("code", "\n".join(code)))
            i += 1
            continue
        if not line.strip():
            flush()
            i += 1
            continue
        m = _HEADING.match(line)
        if m:
            flush()
            blocks.append(("heading", (len(m.group(1)), m.group(2))))
            i += 1
            continue
        if _TABLE_ROW.match(line):
            flush()
            rows = []
            while i < len(lines) and _TABLE_ROW.match(lines[i]):
                if not _TABLE_RULE.match(lines[i]):
                    rows.append(_cells(lines[i]))
                i += 1
            width = max(len(r) for r in rows)
            blocks.append(("table", [r + [""] * (width - len(r)) for r in rows]))
            continue
        for kind, pattern, group in (("bullets", _BULLET, 1), ("numbers", _NUMBER, 2)):
            if pattern.match(line):
                flush()
                items = []
                while i < len(lines) and pattern.match(lines[i]):
                    items.append(pattern.match(lines[i]).group(group).strip())
                    i += 1
                blocks.append((kind, items))
                break
        else:
            if _LABEL.match(line.strip()) and not para and (
                    i + 1 >= len(lines) or not lines[i + 1].strip() or _BULLET.match(lines[i + 1])
                    or _NUMBER.match(lines[i + 1])):
                blocks.append(("heading", (3, line.strip()[:-1])))
            else:
                para.append(line)
            i += 1
    flush()
    return blocks


_INLINE = re.compile(r"(\*\*[^*]+\*\*|__[^_]+__|`[^`]+`|\*[^*\s][^*]*\*|_[^_\s][^_]*_)")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")


def runs(text):
    """Split inline Markdown into (text, bold, italic, code) pieces."""
    text = _LINK.sub(r"\1 (\2)", text)
    out = []
    for piece in _INLINE.split(text):
        if not piece:
            continue
        if piece.startswith(("**", "__")) and len(piece) > 4:
            out.append((piece[2:-2], True, False, False))
        elif piece.startswith("`") and len(piece) > 2:
            out.append((piece[1:-1], False, False, True))
        elif piece[0] in "*_" and piece[-1] == piece[0] and len(piece) > 2:
            out.append((piece[1:-1], False, True, False))
        else:
            out.append((piece, False, False, False))
    return out


def plain(text):
    return "".join(r[0] for r in runs(text))


def has_table(text):
    return any(kind == "table" for kind, _ in parse_blocks(text))


# ----------------------------------------------------------- what was asked
_FORMAT_WORDS = [
    ("pdf", r"pdf"),
    ("docx", r"word(?:\s+(?:doc|document|file))?|docx|\.doc\b|ms\s*word"),
    ("xlsx", r"excel|xlsx|spreadsheet|workbook"),
    ("md", r"markdown|\.md\b"),
    ("txt", r"text\s+file|txt|notepad"),
]
_ASK = re.compile(r"\b(make|create|generate|produce|prepare|export|convert|save|download|give|"
                  r"send|turn|put|write|draft|need|want|as|into|in|to|format)\b", re.I)


def requested_format(message):
    """The file format the user asks for in a chat message ("as a PDF"), or None."""
    text = (message or "").lower()
    if not _ASK.search(text):
        return None
    for fmt, words in _FORMAT_WORDS:
        if re.search(rf"(?<![a-z])(?:{words})(?![a-z])", text):
            return fmt
    return None


def instructions_for(fmt):
    """Told to the AI when the user asked for a file, so its answer makes a good one."""
    label = FORMATS[fmt][2]
    extra = ("Put the data in a Markdown table (| Column | Column | with a |---| line), "
             "one row per item, numbers without currency symbols in their own columns."
             if fmt == "xlsx" else
             "Use Markdown: # for the title, ## for sections, - for bullet points, and "
             "Markdown tables for any tabular data.")
    return (f"The user wants this as a {label} file. The app turns your answer into the "
            f"{label} file and attaches it, so never say you can't create files. Reply with "
            f"the complete document content only, starting with a title. {extra}")


# -------------------------------------------------------------- file names
def safe_name(title, ext):
    base = re.sub(r"[^\w\- ]+", "", plain(title or "")).strip()[:60].strip() or "document"
    return re.sub(r"\s+", "-", base) + ext


_FMT = (r"(?:pdf|word|docx|excel|xlsx|spreadsheet|workbook|markdown|text|txt)"
        r"(?:\s+(?:file|document|doc|report|version|copy|format|sheet))?")
_VERB = (r"(?:please\s+|can\s+you\s+|could\s+you\s+|kindly\s+)*(?:make|create|generate|"
         r"produce|prepare|export|convert|give|send|turn|put|save|write|draft|download)"
         r"(?:\s+me)?")
_ASK_LEAD = re.compile(rf"^\s*{_VERB}\s+(?:(?:this|it|that)\s+)?(?:(?:as|into|to|in)\s+)?"
                       rf"(?:(?:a|an|the)\s+)?{_FMT}\s*(?:(?:of|for|about|on|with|showing|"
                       rf"listing)\s+)?", re.I)
_ASK_TRAIL = re.compile(rf"(?:^|\s+)(?:as|into|to|in)\s+(?:(?:a|an)\s+)?{_FMT}(?:\s+please)?"
                        rf"[\s.?!]*$", re.I)
_VERB_LEAD = re.compile(rf"^\s*{_VERB}\s+(?:(?:a|an|the)\s+)?", re.I)


def title_from_question(question):
    """'Make a PDF of open requests' -> 'Open requests'. Empty if nothing is left."""
    text = _ASK_LEAD.sub("", question or "")
    text = _VERB_LEAD.sub("", _ASK_TRAIL.sub("", text)).strip(" .?!\n")
    text = re.sub(r"[\s,]+please$", "", text, flags=re.I)
    if re.match(r"^(?:it|this|that|them|me)\b", text, re.I):   # "give it to me as a PDF"
        return ""
    if len(text) > 60:
        text = text[:55].rsplit(" ", 1)[0]
    return text[:1].upper() + text[1:] if len(text) >= 3 else ""


def title_from(text, fallback="Answer"):
    for kind, value in parse_blocks(text):
        if kind == "heading":
            return plain(value[1])[:80]
        if kind == "para":
            first = plain(value).split(". ")[0].strip()
            if len(first) > 60:   # cut at a word, so the file name stays readable
                first = first[:50].rsplit(" ", 1)[0]
            return first.rstrip(",;:") or fallback
        break
    return fallback


# ---------------------------------------------------------------------- PDF
_FONT_SETS = [   # regular, bold, italic, mono: the first set found on this machine wins
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf",
     "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf",
     "C:/Windows/Fonts/ariali.ttf", "C:/Windows/Fonts/consola.ttf"),
]
_LATIN1 = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                         "\u2013": "-", "\u2014": "-", "\u2022": "-", "\u2026": "...",
                         "\u00a0": " ", "\u2192": "->", "\u2713": "v", "\u2264": "<=",
                         "\u2265": ">="})


class _Pdf:
    def __init__(self, title):
        from fpdf import FPDF
        self.pdf = FPDF(format="A4")
        self.pdf.set_auto_page_break(True, margin=18)
        self.pdf.set_margins(18, 18, 18)
        self.pdf.set_title(plain(title))
        self.unicode = False
        self.font, self.mono = "helvetica", "courier"
        for regular, bold, italic, mono in _FONT_SETS:
            if os.path.exists(regular) and os.path.exists(bold):
                self.pdf.add_font("body", "", regular)
                self.pdf.add_font("body", "B", bold)
                self.pdf.add_font("body", "I", italic if os.path.exists(italic) else regular)
                self.pdf.add_font("body", "BI", bold)
                if os.path.exists(mono):
                    self.pdf.add_font("mono", "", mono)
                    self.mono = "mono"
                self.font, self.unicode = "body", True
                break
        self.pdf.add_page()

    def t(self, text):
        if self.unicode:
            return text
        return text.translate(_LATIN1).encode("latin-1", "replace").decode("latin-1")

    def md(self, text):
        """fpdf2's own markup: **bold** and __italic__."""
        out = []
        for piece, bold, italic, code in runs(text):
            # Doubled markers are fpdf2's own markup; break them up in ordinary text.
            gap = "\u200b" if self.unicode else " "
            for mark in ("**", "__", "--"):
                piece = self.t(piece).replace(mark, mark[0] + gap + mark[1])
            out.append(f"**{piece}**" if bold else f"__{piece}__" if italic else piece)
        return "".join(out)

    def write(self, blocks):
        pdf = self.pdf
        width = pdf.epw
        for kind, value in blocks:
            if kind == "heading":
                level, text = value
                size = {1: 18, 2: 14}.get(level, 12)
                pdf.set_font(self.font, "B", size)
                pdf.ln(2 if pdf.get_y() > 25 else 0)
                pdf.multi_cell(width, size * 0.55, self.t(plain(text)), new_x="LMARGIN", new_y="NEXT")
                pdf.ln(1.5)
            elif kind == "para":
                pdf.set_font(self.font, "", 11)
                pdf.multi_cell(width, 6, self.md(value), markdown=True, new_x="LMARGIN", new_y="NEXT")
                pdf.ln(2.5)
            elif kind in ("bullets", "numbers"):
                pdf.set_font(self.font, "", 11)
                for n, item in enumerate(value, 1):
                    mark = f"{n}." if kind == "numbers" else ("\u2022" if self.unicode else "-")
                    pdf.set_x(pdf.l_margin + 3)
                    pdf.cell(7, 6, mark)
                    pdf.multi_cell(width - 10, 6, self.md(item), markdown=True,
                                   new_x="LMARGIN", new_y="NEXT")
                    pdf.ln(0.8)
                pdf.ln(2)
            elif kind == "table":
                pdf.set_font(self.font, "", 9.5)
                with pdf.table(first_row_as_headings=len(value) > 1, line_height=5.5,
                               text_align="LEFT", padding=1.5) as table:
                    for row in value:
                        r = table.row()
                        for cell in row:
                            r.cell(self.t(plain(cell)))
                pdf.ln(3)
            elif kind == "code":
                pdf.set_font(self.mono, "", 9.5)
                pdf.set_fill_color(244, 244, 246)
                pdf.multi_cell(width, 5, self.t(value), fill=True, new_x="LMARGIN", new_y="NEXT")
                pdf.ln(2.5)

    def bytes(self):
        return bytes(self.pdf.output())


def to_pdf(text, title):
    doc = _Pdf(title)
    doc.write(parse_blocks(text))
    return doc.bytes()


# --------------------------------------------------------------------- Word
def _word_runs(paragraph, text):
    from docx.shared import Pt
    for piece, bold, italic, code in runs(text):
        run = paragraph.add_run(piece)
        run.bold, run.italic = bold or None, italic or None
        if code:
            run.font.name = "Consolas"
            run.font.size = Pt(10)


def to_docx(text, title):
    from docx import Document as Word
    from docx.shared import Pt
    doc = Word()
    doc.core_properties.title = plain(title)
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    for kind, value in parse_blocks(text):
        if kind == "heading":
            level, heading = value
            doc.add_heading(plain(heading), level=min(level, 4) if level > 1 else 0 if
                            not doc.paragraphs else 1)
        elif kind == "para":
            _word_runs(doc.add_paragraph(), value)
        elif kind in ("bullets", "numbers"):
            style = "List Bullet" if kind == "bullets" else "List Number"
            for item in value:
                _word_runs(doc.add_paragraph(style=style), item)
        elif kind == "table":
            table = doc.add_table(rows=len(value), cols=len(value[0]))
            table.style = "Table Grid"
            for r, row in enumerate(value):
                for c, cell in enumerate(row):
                    para = table.cell(r, c).paragraphs[0]
                    _word_runs(para, f"**{plain(cell)}**" if r == 0 and len(value) > 1 else cell)
            doc.add_paragraph()
        elif kind == "code":
            para = doc.add_paragraph()
            run = para.add_run(value)
            run.font.name = "Consolas"
            run.font.size = Pt(10)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# -------------------------------------------------------------------- Excel
_NUMBER_CELL = re.compile(r"^[-+]?(?:KES|KSh|Ksh|USD|\$|€|£)?\s?[-+]?[\d,]*\.?\d+%?$", re.I)


def _cell_value(text):
    text = plain(text).strip()
    if _NUMBER_CELL.match(text) and any(ch.isdigit() for ch in text):
        raw = re.sub(r"(?i)kes|ksh|usd|[$€£,\s]", "", text)
        try:
            if raw.endswith("%"):
                return float(raw[:-1]) / 100
            number = float(raw)
            return int(number) if number.is_integer() and "." not in raw else number
        except ValueError:
            pass
    return text


def _fill_sheet(ws, rows, header=True):
    from openpyxl.styles import Font, PatternFill
    for row in rows:
        ws.append([_cell_value(c) for c in row])
    if header and len(rows) > 1:
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="E8E6F4")
        ws.freeze_panes = "A2"
    for col in ws.columns:
        longest = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max(10, longest + 2), 60)


_LABEL_VALUE = re.compile(r"^(?P<label>[^:]{1,80}?):\s+(?P<value>\S.*)$")


def _text_sheet(ws, text):
    """An answer without tables: headings as bold rows, "Label: value" lines split into
    two columns (numbers as real numbers), everything else one line per row."""
    from openpyxl.styles import Font
    bold_rows = []

    def add(line):
        line = plain(line).strip()
        if not line:
            return
        m = _LABEL_VALUE.match(line)
        ws.append([m.group("label").strip(), _cell_value(m.group("value"))] if m else [line])

    for kind, value in parse_blocks(text or ""):
        if kind == "heading":
            if ws.max_row > 1 or ws["A1"].value is not None:
                ws.append([])
            ws.append([plain(value[1]).strip()])
            bold_rows.append(ws.max_row)
        elif kind in ("bullets", "numbers"):
            for item in value:
                add(item)
        elif kind == "code":
            for line in value.splitlines():
                if line.strip():
                    ws.append([line])
        else:
            add(value)
    for r in bold_rows:
        ws.cell(row=r, column=1).font = Font(bold=True)
    for col in ws.columns:
        longest = max((len(str(c.value)) for c in col if c.value is not None), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(max(10, longest + 2), 80)


def to_xlsx(text, title, rows=None):
    """Each table becomes a sheet; without tables, one line of text per row."""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    tables = [rows] if rows is not None else [v for k, v in parse_blocks(text) if k == "table"]
    if tables:
        for n, table in enumerate(tables):
            sheet = ws if n == 0 else wb.create_sheet()
            sheet.title = "Table" if len(tables) == 1 else f"Table {n + 1}"
            _fill_sheet(sheet, table)
    else:
        ws.title = "Answer"
        _text_sheet(ws, text)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# --------------------------------------------------------------------- text
def to_txt(text):
    lines = []
    for kind, value in parse_blocks(text):
        if kind == "heading":
            heading = plain(value[1])
            lines += [heading, ("=" if value[0] == 1 else "-") * len(heading)]
        elif kind == "para":
            lines.append(plain(value))
        elif kind == "bullets":
            lines += [f"- {plain(i)}" for i in value]
        elif kind == "numbers":
            lines += [f"{n}. {plain(i)}" for n, i in enumerate(value, 1)]
        elif kind == "table":
            widths = [max(len(plain(r[c])) for r in value) for c in range(len(value[0]))]
            for n, row in enumerate(value):
                lines.append("  ".join(plain(c).ljust(w) for c, w in zip(row, widths)).rstrip())
                if n == 0 and len(value) > 1:
                    lines.append("  ".join("-" * w for w in widths))
        elif kind == "code":
            lines.append(value)
        lines.append("")
    return "\n".join(lines).strip() + "\n"


# ------------------------------------------------------------------ exports
def export_text(text, fmt, title=None, question=None):
    """Make a document from an answer's text (titled after the question, if given)."""
    if fmt not in FORMATS:
        raise DocumentError(f"Choose one of: {', '.join(FORMATS)}")
    text = (text or "")[:MAX_TEXT]
    if not text.strip():
        raise DocumentError("There's nothing to put in the document")
    title = title or title_from_question(question) or title_from(text)
    mime, ext, _ = FORMATS[fmt]
    if fmt == "pdf":
        data = to_pdf(text, title)
    elif fmt == "docx":
        data = to_docx(text, title)
    elif fmt == "xlsx":
        data = to_xlsx(text, title)
    elif fmt == "md":
        data = text.encode("utf-8")
    else:
        data = to_txt(text).encode("utf-8")
    return Document(data, mime, safe_name(title, ext))


# ------------------------------------------------------- uploaded files
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
DOCX_MIME = FORMATS["docx"][0]
XLSX_MIME = FORMATS["xlsx"][0]
OFFICE_TEXT_LIMIT = 150_000   # characters of a Word or Excel file read into the chat


def _md_cell(value):
    return str("" if value is None else value).replace("|", "/").replace("\n", " ").strip()


def _md_table(rows):
    rows = [r for r in rows if any(c for c in r)]
    if not rows:
        return []
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
    return out + ["| " + " | ".join(r) + " |" for r in rows[1:]]


def docx_markdown(data):
    """A Word file's text as light Markdown: headings, lists and tables in order."""
    from docx import Document as Word
    from docx.table import Table
    try:
        doc = Word(io.BytesIO(data))
    except Exception as exc:
        raise DocumentError("That Word file can't be read") from exc
    lines = []
    for item in doc.iter_inner_content():
        if isinstance(item, Table):
            lines += _md_table([[_md_cell(c.text) for c in row.cells] for row in item.rows]) + [""]
            continue
        text = item.text.strip()
        style = (item.style.name if item.style is not None else "").lower()
        if not text:
            lines.append("")
        elif style == "title":
            lines.append(f"# {text}")
        elif style.startswith("heading"):
            level = int(re.sub(r"\D", "", style) or 1)
            lines.append(f"{'#' * min(level + 1, 6)} {text}")
        elif "list" in style:
            lines.append(f"- {text}")
        else:
            lines.append(text)
    return "\n".join(lines).strip()[:OFFICE_TEXT_LIMIT]


def xlsx_markdown(data, max_rows=1000):
    """An Excel file's sheets as Markdown tables (values, not formulas)."""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise DocumentError("That Excel file can't be read") from exc
    lines = []
    for ws in wb.worksheets:
        rows = []
        for row in ws.iter_rows(values_only=True):
            cells = [_md_cell(v) for v in row]
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                rows.append(cells)
            if len(rows) >= max_rows:
                break
        if rows:
            lines += [f"## {ws.title}", ""] + _md_table(rows) + [""]
    wb.close()
    return "\n".join(lines).strip()[:OFFICE_TEXT_LIMIT]


def office_text(mime_type, data):
    """Text of a Word or Excel upload, for the AI to read."""
    return docx_markdown(data) if mime_type == DOCX_MIME else xlsx_markdown(data)


def convert_targets(mime_type):
    """Formats an uploaded file of this type can be converted to."""
    if mime_type == DOCX_MIME:
        return ["pdf", "txt", "md"]
    if mime_type == XLSX_MIME:
        return ["pdf", "docx", "txt"]
    if mime_type in IMAGE_TYPES:
        return ["pdf", "docx"]
    if mime_type == "application/pdf":
        return ["docx", "txt", "md"]
    if mime_type == "text/csv":
        return ["xlsx", "pdf", "docx"]
    if mime_type == "application/json":
        return ["pdf", "docx", "txt"]
    if mime_type in ("text/plain", "text/markdown"):
        return ["pdf", "docx", "md", "txt"]
    return []


def _pdf_text(data):
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "").strip() for p in reader.pages]
    except Exception as exc:   # damaged or encrypted PDFs
        raise DocumentError("That PDF can't be read (it may be damaged or password "
                            "protected)") from exc
    text = "\n\n".join(p for p in pages if p)
    if not text.strip():
        raise DocumentError("That PDF has no text to convert (it may be a scanned image)")
    return text


def _image_to_pdf(data, title):
    from fpdf import FPDF
    pdf = FPDF(format="A4")
    pdf.set_title(title)
    pdf.add_page()
    try:
        pdf.image(io.BytesIO(data), x=10, y=10, w=pdf.w - 20, h=pdf.h - 20, keep_aspect_ratio=True)
    except Exception as exc:
        raise DocumentError("That image can't be converted") from exc
    return bytes(pdf.output())


def _image_to_docx(data, title):
    from docx import Document as Word
    from docx.shared import Cm
    doc = Word()
    doc.core_properties.title = title
    try:
        doc.add_picture(io.BytesIO(data), width=Cm(16))
    except Exception as exc:   # python-docx can't place WebP
        raise DocumentError("That image type can't go into Word; convert it to PDF instead") from exc
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def convert_upload(filename, mime_type, data, fmt):
    """Convert an uploaded file's bytes to another format."""
    if fmt not in convert_targets(mime_type):
        raise DocumentError("That file can't be converted to this format")
    stem = os.path.splitext(filename)[0] or "file"
    out_mime, ext, _ = FORMATS[fmt]
    name = safe_name(stem, ext)
    if mime_type in IMAGE_TYPES:
        data = _image_to_pdf(data, stem) if fmt == "pdf" else _image_to_docx(data, stem)
        return Document(data, out_mime, name)
    if mime_type == "text/csv":
        rows = [r for r in csv.reader(io.StringIO(data.decode("utf-8-sig"))) if any(r)]
        if not rows:
            raise DocumentError("That CSV file is empty")
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        if fmt == "xlsx":
            return Document(to_xlsx("", stem, rows=rows), out_mime, name)
        text = "\n".join("| " + " | ".join(c.replace("|", "/") for c in r) + " |" for r in rows)
        return Document(export_text(f"# {stem}\n\n{text}", fmt, stem).data, out_mime, name)
    if mime_type in (DOCX_MIME, XLSX_MIME):
        text = office_text(mime_type, data)
        if not text.strip():
            raise DocumentError("That file has no text to convert")
        if mime_type == XLSX_MIME:
            text = f"# {stem}\n\n{text}"
    elif mime_type == "application/pdf":
        text = _pdf_text(data)
    elif mime_type == "application/json":
        try:
            text = "```\n" + json.dumps(json.loads(data), indent=2, ensure_ascii=False) + "\n```"
        except ValueError:
            text = "```\n" + data.decode("utf-8", "replace") + "\n```"
    else:
        text = data.decode("utf-8", "replace")
    return Document(export_text(text, fmt, stem).data, out_mime, name)
