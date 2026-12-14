"""AuditPulse PDF report, laid out like the HTML client report.

Pure ReportLab: no browser needed, so it works the same on every server.
A4 landscape. `build_pdf(report)` takes the dictionary made by
`views.build_pdf_context()` and returns the PDF as bytes.
"""

from io import BytesIO
import logging
from pathlib import Path
from xml.sax.saxutils import escape

import fitz
from reportlab.lib.colors import HexColor, white
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, NextPageTemplate, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle)

logger = logging.getLogger("auditpulse")

HERE = Path(__file__).parent
FONTS = HERE / "fonts"
VE_LOGO_SVG = HERE / "templates" / "audits" / "ve_logo.svg"

# Colours from the HTML report
INK, MUTED, TEAL, BRAND = HexColor("#1a2027"), HexColor("#4c4c4c"), HexColor("#007982"), HexColor("#03d5b2")
COVER, BORDER, SUBTLE = HexColor("#093336"), HexColor("#e1e1e1"), HexColor("#6b6f76")
DANGER, DANGER_TEXT, DANGER_LIGHT = HexColor("#d72c2c"), HexColor("#b81414"), HexColor("#fbefef")
WARNING, WARNING_TEXT, WARNING_LIGHT = HexColor("#ffc165"), HexColor("#6e4200"), HexColor("#fff6e9")
SUCCESS, INFO_HOVER, INFO_LIGHT = HexColor("#008650"), HexColor("#0e2ec9"), HexColor("#e2e6f8")
DARK_MUTED, DARK_LINE = HexColor("#9cc3bd"), HexColor("#2a5357")

PAGE_W, PAGE_H = landscape(A4)
MARGIN = 48
CONTENT_W = PAGE_W - 2 * MARGIN
BODY_BOTTOM, BODY_TOP = 52, 74
BODY_H = PAGE_H - BODY_BOTTOM - BODY_TOP

PRIORITY = {
    "critical": ("Critical Priority", DANGER_TEXT, white),
    "high": ("High Priority", DANGER, white),
    "medium": ("Medium Priority", WARNING, WARNING_TEXT),
    "low": ("Low Priority", BORDER, INK),
}
ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
MAX_IMAGES_PER_AREA = 8
MAX_IMAGE_PX = 1600


# ---------- Fonts and logos (prepared once) ----------
_ready = {}


def _register_fonts():
    if _ready.get("fonts"):
        return
    for weight in ("Regular", "Medium", "SemiBold", "Bold"):
        pdfmetrics.registerFont(TTFont(f"Inter-{weight}", str(FONTS / f"Inter-{weight}.ttf")))
    _ready["fonts"] = True


def _logo(color):
    """Virtual Employee logo as PNG bytes, with the words in `color` (white on dark pages, ink on light)."""
    key = f"logo-{color}"
    if key not in _ready:
        try:
            svg = VE_LOGO_SVG.read_text(encoding="utf-8")
            head, _, tail = svg.partition("</mask>")
            svg = head + "</mask>" + tail.replace('fill="white"', f'fill="{color}"')
            document = fitz.open(stream=svg.encode("utf-8"), filetype="svg")
            _ready[key] = document[0].get_pixmap(matrix=fitz.Matrix(8, 8), alpha=True).tobytes("png")
            document.close()
        except Exception as error:  # the report must still build without the logo
            logger.warning("   report: could not prepare the Virtual Employee logo: %s", error)
            _ready[key] = b""
    return _ready[key]


def _image_reader(data):
    """ImageReader for evidence bytes, scaled down so big uploads don't bloat the PDF."""
    try:
        from PIL import Image as PILImage

        picture = PILImage.open(BytesIO(data))
        picture.load()
        if max(picture.size) > MAX_IMAGE_PX:
            picture.thumbnail((MAX_IMAGE_PX, MAX_IMAGE_PX))
            buffer = BytesIO()
            if picture.mode in ("RGBA", "LA", "P"):
                picture.save(buffer, "PNG", optimize=False)
            else:
                picture.convert("RGB").save(buffer, "JPEG", quality=85)
            data = buffer.getvalue()
        return ImageReader(BytesIO(data))
    except Exception as error:
        logger.warning("   report: skipped an image that could not be read: %s", error)
        return None


# ---------- Text helpers ----------
def esc(text, limit=None):
    text = " ".join(str(text or "").split())
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return escape(text)


def style(name, font="Regular", size=11, leading=None, color=INK, **kw):
    return ParagraphStyle(name, fontName=f"Inter-{font}", fontSize=size, leading=leading or size * 1.35, textColor=color, **kw)


def styles():
    return {
        "eyebrow": style("eyebrow", "SemiBold", 10.5, color=TEAL, spaceAfter=10),
        "h2": style("h2", "SemiBold", 26, 30, spaceAfter=6),
        "lead": style("lead", "Medium", 14, 19, color=MUTED, spaceAfter=18),
        "body": style("body", size=11, leading=15.5, color=MUTED),
        "card_title": style("cardtitle", "SemiBold", 13, 17),
    }


class Pill(Flowable):
    def __init__(self, text, bg, fg, size=9):
        super().__init__()
        self.text, self.bg, self.fg, self.size = text, bg, fg, size
        self.w = pdfmetrics.stringWidth(text, "Inter-Medium", size) + 16
        self.h = size + 9

    def wrap(self, *_):
        return self.w, self.h

    def draw(self):
        canvas = self.canv
        canvas.setFillColor(self.bg)
        canvas.roundRect(0, 0, self.w, self.h, self.h / 2, stroke=0, fill=1)
        canvas.setFillColor(self.fg)
        canvas.setFont("Inter-Medium", self.size)
        canvas.drawCentredString(self.w / 2, self.h / 2 - self.size * 0.35, self.text)


class DrawnImage(Flowable):
    """A picture drawn from an ImageReader (the evidence is already in memory)."""

    def __init__(self, reader, width, height):
        super().__init__()
        self.reader, self.width, self.height = reader, width, height

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        self.canv.drawImage(self.reader, 0, 0, self.width, self.height, mask="auto")


def score_pill(score):
    if score is None:
        return None
    if score >= 70:  # same bands as the HTML report
        return ("Good", SUCCESS, white)
    if score >= 40:
        return ("Needs work", WARNING, WARNING_TEXT)
    return ("Weak", DANGER, white)


def card(rows, bg=white, border=BORDER, padding=18, col_widths=None, radius=14):
    table = Table(rows, colWidths=col_widths)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg), ("BOX", (0, 0), (-1, -1), 0.8, border),
        ("ROUNDEDCORNERS", [radius, radius, radius, radius]), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), padding), ("RIGHTPADDING", (0, 0), (-1, -1), padding),
        ("TOPPADDING", (0, 0), (-1, -1), padding - 2), ("BOTTOMPADDING", (0, 0), (-1, -1), padding),
    ]))
    return table


def row_of(cells, gap):
    """Equal-width cards side by side."""
    count = len(cells)
    widths = [(CONTENT_W - (count - 1) * gap) / count + (gap if index < count - 1 else 0) for index in range(count)]
    table = Table([cells], colWidths=widths)
    table.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), gap), ("RIGHTPADDING", (-1, 0), (-1, 0), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def grid_of(cells, columns, gap, row_gap=10):
    rows = [cells[index:index + columns] for index in range(0, len(cells), columns)]
    tables = []
    for row in rows:
        row = row + [""] * (columns - len(row))
        tables += [row_of(row, gap), Spacer(1, row_gap)]
    return tables[:-1]


def finding_card(st, finding, width):
    label, bg, fg = PRIORITY.get(finding["priority"], PRIORITY["medium"])
    pill = Pill(label, bg, fg)
    body = [Paragraph(esc(finding["title"], 160), st["card_title"])]
    if finding["text"]:
        body += [Spacer(1, 3), Paragraph(esc(finding["text"], 600), st["body"])]
    return card([[body, pill]], col_widths=[width - pill.w - 30, pill.w + 30], padding=14)


def info_box(title, items, numbered=False, padding=18, limit=300):
    head = Paragraph(title, style("infoh", "SemiBold", 13, 17, color=INFO_HOVER, spaceAfter=6))
    line_style = style("infoli", size=11, leading=15.5, color=INK, spaceAfter=3)
    lines = [Paragraph(f"{index}. {esc(item, limit)}" if numbered else f"•&nbsp;&nbsp;{esc(item, limit)}", line_style)
             for index, item in enumerate(items, start=1)]
    return card([[[head] + lines]], bg=INFO_LIGHT, border=HexColor("#b9c3ee"), radius=16, padding=padding)


def picture(reader, caption, max_w, max_h):
    width, height = reader.getSize()
    scale = min(max_w / width, max_h / height)
    image = DrawnImage(reader, width * scale, height * scale)
    rows = [[image]]
    if caption:
        rows.append([Paragraph(esc(caption, 120), style("cap", "Medium", 9.5, 12, color=SUBTLE, alignment=1))])
    shot = card(rows, padding=6, col_widths=[width * scale + 12], radius=14)
    shot.hAlign = "CENTER"
    return shot


def section_head(st, eyebrow, title, lead=None, pill=None):
    out = [Paragraph(esc(eyebrow, 140), st["eyebrow"])]
    if pill:
        pill_flow = Pill(*pill, size=10)
        title_w = min(pdfmetrics.stringWidth(title, "Inter-SemiBold", 26) + 16, CONTENT_W - pill_flow.w - 10)
        heading = Table([[Paragraph(esc(title, 90), st["h2"]), pill_flow]], colWidths=[title_w, pill_flow.w + 4], hAlign="LEFT")
        heading.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 12)]))
        out.append(heading)
    else:
        out.append(Paragraph(esc(title, 90), st["h2"]))
    out.append(Paragraph(esc(lead, 320), st["lead"]) if lead else Spacer(1, 16))
    return out


# ---------- Page furniture ----------
def ap_mark(canvas, x, y, size):
    side = (size - 2) / 2
    for index, (dx, dy) in enumerate([(0, side + 2), (side + 2, side + 2), (0, 0), (side + 2, 0)]):
        canvas.setFillColor(HexColor("#66d9d1") if index in (1, 2) else HexColor("#27c5bd"))
        canvas.rect(x + dx, y + dy, side, side, stroke=0, fill=1)


def brand_row(canvas, report, y, dark):
    """Virtual Employee logo on the left, AuditPulse on the right, on one line. Both are links."""
    logo = _logo("#FFFFFF" if dark else "#1A2027")
    height = 30 if dark else 22
    width = height * 113 / 36
    if logo:
        canvas.drawImage(ImageReader(BytesIO(logo)), MARGIN, y - height / 2, width, height, mask="auto")
    else:
        canvas.setFont("Inter-SemiBold", 12)
        canvas.setFillColor(white if dark else INK)
        canvas.drawString(MARGIN, y - 4, "Virtual Employee")
    canvas.linkURL(report["ve_url"], (MARGIN, y - height / 2, MARGIN + width, y + height / 2), relative=0)
    size = 15 if dark else 12
    tag = "  |  Digital growth studio"
    name_w = pdfmetrics.stringWidth("AuditPulse", "Inter-Bold", size)
    tag_w = pdfmetrics.stringWidth(tag, "Inter-Regular", size)
    mark = size * 1.1
    right = PAGE_W - MARGIN
    x = right - name_w - tag_w - mark - 8
    ap_mark(canvas, x, y - mark / 2, mark)
    canvas.setFillColor(white if dark else INK)
    canvas.setFont("Inter-Bold", size)
    canvas.drawString(x + mark + 8, y - size * 0.36, "AuditPulse")
    canvas.setFont("Inter-Regular", size)
    canvas.setFillColor(HexColor("#c9dcd9") if dark else MUTED)
    canvas.drawString(x + mark + 8 + name_w, y - size * 0.36, tag)
    canvas.linkURL(report["app_url"], (x, y - height / 2, right, y + height / 2), relative=0)


def footer(canvas, report, page_no, dark=False):
    y = 26
    canvas.setStrokeColor(DARK_LINE if dark else BORDER)
    canvas.setLineWidth(0.6)
    canvas.line(MARGIN, y + 14, PAGE_W - MARGIN, y + 14)
    canvas.setFont("Inter-Regular", 8.5)
    canvas.setFillColor(DARK_MUTED if dark else SUBTLE)
    left = " · ".join(part for part in (report["client"], report["audit_type"], report["version_label"]) if part)
    canvas.drawString(MARGIN, y, left[:110])
    parts = [("AuditPulse", report["app_url"]), ("  ·  a product of ", None), ("Virtual Employee", report["ve_url"]), (f"   ·   Page {page_no}", None)]
    total = sum(pdfmetrics.stringWidth(text, "Inter-Medium" if url else "Inter-Regular", 8.5) for text, url in parts)
    x = PAGE_W - MARGIN - total
    for text, url in parts:
        font = "Inter-Medium" if url else "Inter-Regular"
        width = pdfmetrics.stringWidth(text, font, 8.5)
        canvas.setFont(font, 8.5)
        canvas.setFillColor((BRAND if dark else TEAL) if url else (DARK_MUTED if dark else SUBTLE))
        canvas.drawString(x, y, text)
        if url:
            canvas.linkURL(url, (x, y - 3, x + width, y + 10), relative=0)
        x += width


def draw_cover(canvas, report):
    canvas.setFillColor(COVER)
    canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    brand_row(canvas, report, PAGE_H - 44, dark=True)
    x = MARGIN
    title = Paragraph(esc(report["audit_type"], 60), style("covertitle", "SemiBold", 44, 48, color=white))
    _, title_h = title.wrap(PAGE_W * 0.44, 200)
    title.drawOn(canvas, x, PAGE_H - 150 - title_h)
    if report["cover_sub"]:
        sub = Paragraph(esc(report["cover_sub"], 200), style("coversub", size=15, leading=21, color=HexColor("#e1e1e1")))
        _, sub_h = sub.wrap(PAGE_W * 0.44, 200)
        sub.drawOn(canvas, x, PAGE_H - 170 - title_h - sub_h)
    canvas.setFont("Inter-Medium", 12)
    canvas.setFillColor(BRAND)
    canvas.drawString(x, 150, "Prepared for:")
    canvas.setFillColor(white)
    canvas.setFont("Inter-SemiBold", 15)
    canvas.drawString(x, 128, report["client"][:60])
    if report["domain"]:
        canvas.setFont("Inter-Regular", 12)
        canvas.drawString(x, 109, report["domain"][:60] + "  ↗")
        canvas.linkURL(report["website"], (x, 104, x + pdfmetrics.stringWidth(report["domain"][:60] + "  ↗", "Inter-Regular", 12), 120), relative=0)
    meta = [f"{report['report_date']:%B %d, %Y}"]
    if report["version_label"]:
        meta.append(report["version_label"])
    if report["creator"]:
        meta.append(f"Prepared by {report['creator']}")
    canvas.setFillColor(HexColor("#c9dcd9"))
    canvas.setFont("Inter-Regular", 11)
    canvas.drawString(x, 70, "  ·  ".join(meta)[:120])

    # Browser frame on the right with the homepage screenshot (or the client's initials)
    bx, by, bw, bh = PAGE_W * 0.53, 64, PAGE_W * 0.47, PAGE_H - 160
    canvas.setFillColor(HexColor("#191c1f"))
    canvas.roundRect(bx, by, bw + 20, bh, 10, stroke=0, fill=1)
    for index, colour in enumerate(("#ff5e54", "#ffbd2e", "#28c840")):
        canvas.setFillColor(HexColor(colour))
        canvas.circle(bx + 16 + index * 13, by + bh - 14, 3.6, stroke=0, fill=1)
    canvas.setFillColor(HexColor("#2b2f33"))
    canvas.roundRect(bx + 70, by + bh - 22, bw - 110, 16, 5, stroke=0, fill=1)
    canvas.setFillColor(HexColor("#c9c9c9"))
    canvas.setFont("Inter-Regular", 8)
    canvas.drawCentredString(bx + 70 + (bw - 110) / 2, by + bh - 17, (report["domain"] or report["client"])[:60])
    shot_h = bh - 28
    reader = report.get("cover_image")
    canvas.saveState()
    path = canvas.beginPath()
    path.rect(bx, by, bw, shot_h)
    canvas.clipPath(path, stroke=0)
    if reader:
        width, height = reader.getSize()
        scale = max(bw / width, shot_h / height)  # fill the frame, crop what doesn't fit
        canvas.drawImage(reader, bx, by + shot_h - height * scale, width * scale, height * scale)
    else:
        canvas.setFillColor(HexColor("#0e3d41"))
        canvas.rect(bx, by, bw, shot_h, stroke=0, fill=1)
        canvas.setFillColor(HexColor("#16504f"))
        canvas.roundRect(bx + bw / 2 - 48, by + shot_h / 2 - 20, 96, 96, 26, stroke=0, fill=1)
        canvas.setFillColor(BRAND)
        canvas.setFont("Inter-SemiBold", 38)
        canvas.drawCentredString(bx + bw / 2, by + shot_h / 2 + 15, report["initials"])
        canvas.setFillColor(white)
        canvas.setFont("Inter-Medium", 16)
        canvas.drawCentredString(bx + bw / 2, by + shot_h / 2 - 50, (report["domain"] or report["client"])[:40])
    canvas.restoreState()


# ---------- The document ----------
def build_pdf(report):
    _register_fonts()
    st = styles()
    buffer = BytesIO()
    doc = BaseDocTemplate(buffer, pagesize=(PAGE_W, PAGE_H), title=f"{report['client']} | {report['audit_type']}",
                          author="AuditPulse by Virtual Employee", subject=report["audit_type"], creator="AuditPulse")

    def on_cover(canvas, _doc):
        canvas.saveState()
        draw_cover(canvas, report)
        canvas.restoreState()

    def on_content(canvas, document):
        canvas.saveState()
        brand_row(canvas, report, PAGE_H - 30, dark=False)
        canvas.setStrokeColor(BORDER)
        canvas.line(MARGIN, PAGE_H - 50, PAGE_W - MARGIN, PAGE_H - 50)
        footer(canvas, report, document.page)
        canvas.restoreState()

    def on_closing(canvas, document):
        canvas.saveState()
        canvas.setFillColor(INK)
        canvas.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
        brand_row(canvas, report, PAGE_H - 44, dark=True)
        footer(canvas, report, document.page, dark=True)
        canvas.restoreState()

    def frame(fid, top=BODY_TOP):
        return Frame(MARGIN, BODY_BOTTOM, CONTENT_W, PAGE_H - BODY_BOTTOM - top, id=fid, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)

    doc.addPageTemplates([
        PageTemplate("cover", frames=[Frame(0, 0, PAGE_W, PAGE_H, id="cover")], onPage=on_cover),
        PageTemplate("content", frames=[frame("body")], onPage=on_content),
        PageTemplate("closing", frames=[frame("closing", top=110)], onPage=on_closing),
    ])
    story = [NextPageTemplate("content"), PageBreak()]
    audit_type = report["audit_type"]

    # 1. Top opportunities + what it means
    opportunities = report["opportunities"]
    if opportunities:
        names = [item["title"] for item in opportunities]
        joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        count = len(opportunities)
        story += section_head(st, "Top Opportunities", f"{count} Clear Opportunit{'y' if count == 1 else 'ies'} to Improve", f"The biggest gaps are in {joined}.")
        cells = []
        for index, item in enumerate(opportunities, start=1):
            urgent = item["priority"] in ("critical", "high")
            label, bg, fg = PRIORITY[item["priority"]]
            issues = item["count"]
            cells.append(card([[[Paragraph(f"{index:02d}", style("num", "Medium", 11, color=SUBTLE, spaceAfter=6)),
                                 Paragraph(esc(item["title"], 60), style("opt", "SemiBold", 17, 21, spaceAfter=6)),
                                 Paragraph(esc(item["desc"], 110), style("optd", size=12, leading=16, color=MUTED, spaceAfter=12)),
                                 Pill(f"{issues} issue{'s' if issues != 1 else ''} found: {label}", bg, fg)]]],
                              bg=DANGER_LIGHT if urgent else WARNING_LIGHT, border=HexColor("#efb9b9") if urgent else WARNING, padding=16, radius=18))
        story.append(row_of(cells + [""] * (3 - len(cells)), 14))
    else:
        story += section_head(st, audit_type, "Overview", report["goal"] or "No findings have been recorded for this audit yet.")
    if report["summary"]:
        story += [Spacer(1, 18), info_box("What Does This Mean?", [report["summary"]], limit=1200)]
    elif opportunities and report["goal"]:
        story += [Spacer(1, 18), info_box("The Goal", [report["goal"]], limit=1200)]

    # 2. One page per area (+ an evidence page when it has pictures)
    for number, area in enumerate(report["areas"], start=1):
        story.append(PageBreak())
        pill = score_pill(area["score"])
        story += section_head(st, f"{audit_type} / Finding {number:02d} · {area['title']}", area["title"], area["notes"],
                              pill=(f"{area['score']}/100 · {pill[0]}",) + pill[1:] if pill else None)
        head_h = sum(flow.wrap(CONTENT_W, BODY_H)[1] + flow.getSpaceAfter() for flow in story[-3:])
        right = []
        if area["why"]:
            right.append(info_box("Why It Matters?", area["why"]))
        if area["actions"]:
            right += [Spacer(1, 10)] if right else []
            right.append(info_box("Recommended Action", area["actions"], numbered=True))
        left_w = CONTENT_W * 0.6 if right else CONTENT_W
        left = []
        for finding in area["findings"]:
            left += [finding_card(st, finding, left_w - (10 if right else 0)), Spacer(1, 8)]
        if not left:
            left = [Paragraph("No findings were logged for this area.", st["body"])]
        placed = False
        if right:
            columns = Table([[left, right]], colWidths=[left_w, CONTENT_W - left_w])
            columns.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 10),
                                         ("LEFTPADDING", (1, 0), (1, 0), 6), ("RIGHTPADDING", (1, 0), (1, 0), 0), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
            _, needed = columns.wrap(CONTENT_W, 100000)
            if needed <= BODY_H - head_h - 8:
                story.append(columns)
                placed = True
        if not placed:  # too much for one page side by side: stack it so it can run over pages
            for finding in area["findings"]:
                story += [finding_card(st, finding, CONTENT_W), Spacer(1, 8)]
            if not area["findings"]:
                story.append(left[0])
            for box in right:
                story += [Spacer(1, 6), box] if isinstance(box, Table) else []
        images = area["images"][:MAX_IMAGES_PER_AREA]
        if images:
            story += [PageBreak(), Paragraph(esc(f"{audit_type} / Finding {number:02d} · {area['title']}", 140), st["eyebrow"]),
                      Paragraph("Evidence", style("evh", "SemiBold", 22, 26, spaceAfter=16))]
            columns = 1 if len(images) == 1 else 2
            cell_w = (CONTENT_W - 16) / columns - 14
            max_h = 320 if columns == 1 else 290
            shots = [picture(reader, caption, cell_w if columns > 1 else CONTENT_W * 0.62, max_h) for reader, caption in images]
            story += grid_of(shots, columns, 16, row_gap=14)

    # 3. Current performance + scorecard
    story.append(PageBreak())
    story += section_head(st, f"{audit_type} / Scorecard", "Current Performance", report["goal"])
    stat_cells = []
    for label, value, pill in report["stats"]:
        content = [Paragraph(label, style("sl", size=11, color=MUTED, spaceAfter=8))]
        if pill:
            value_row = Table([[Paragraph(value, style("sv2", "SemiBold", 24, 28)), Pill(*pill)]], hAlign="LEFT")
            value_row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 8), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            content.append(value_row)
        else:
            content.append(Paragraph(value, style("sv", "SemiBold", 24, 28)))
        stat_cells.append(card([[content]], padding=13, radius=16))
    story += [row_of(stat_cells, 10), Spacer(1, 22)]
    if report["scorecard"]:
        story.append(Paragraph("How Each Area Scored", style("sub0", "SemiBold", 17, 22, spaceAfter=12)))
        rows = [[Paragraph(text, style("th", "SemiBold", 11)) for text in ("Area", "Score", "Rating", "Findings", "Most urgent")]]
        for area in report["scorecard"]:
            pill = score_pill(area["score"])
            urgent = PRIORITY.get(area["top_priority"]) if area["top_priority"] else None
            rows.append([Paragraph(esc(area["title"], 70), style("td", "Medium", 11)),
                         Paragraph(f"{area['score']}/100" if area["score"] is not None else "Not scored", style("td2", size=11)),
                         Pill(*pill) if pill else Paragraph("—", style("td4", size=11, color=SUBTLE)),
                         Paragraph(str(area["finding_count"]), style("td3", size=11)),
                         Pill(*urgent) if urgent else Paragraph("—", style("td5", size=11, color=SUBTLE))])
        table = Table(rows, colWidths=[CONTENT_W * width for width in (0.34, 0.14, 0.17, 0.12, 0.23)], repeatRows=1)
        table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                   ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 18), ("BOX", (0, 0), (-1, -1), 0.8, BORDER), ("ROUNDEDCORNERS", [14, 14, 14, 14])]))
        story.append(table)

    # 4. Roadmap + 90-day targets
    if report["roadmap"] or report["kpis"]:
        story.append(PageBreak())
        story += section_head(st, f"{audit_type} / Roadmap", "From Audit Findings to Growth",
                              "A 90-day plan, most urgent work first." if report["roadmap"] else "Targets for the next 90 days.")
        if report["roadmap"]:
            cells = []
            for group in report["roadmap"]:
                content = [Paragraph(esc(group["heading"], 40).upper(), style("ph", "SemiBold", 10, color=INFO_HOVER, spaceAfter=6)),
                           Paragraph(esc(group["title"], 60), style("pt", "SemiBold", 17, 21, spaceAfter=10))]
                if group["priority"]:
                    content.append(Pill(*PRIORITY[group["priority"]]))
                content.append(Spacer(1, 12))
                content += [Paragraph(f"•&nbsp;&nbsp;{esc(item, 140)}", style("pi", size=11.5, leading=16, color=MUTED, spaceAfter=5)) for item in group["items"]]
                if group["more"]:
                    content.append(Paragraph(f"+ {group['more']} more", style("pm", "Medium", 11, color=SUBTLE)))
                if group["owners"]:
                    content.append(Paragraph(esc("Owner: " + ", ".join(group["owners"]), 120), style("po", size=10, color=SUBTLE, spaceBefore=6)))
                cells.append(card([[content]], padding=20, radius=18))
            story += grid_of(cells, 3, 14, row_gap=14)
        if report["kpis"]:
            story += [Spacer(1, 22), Paragraph("Current vs. 90-Day Targets", style("sub", "SemiBold", 17, 22, spaceAfter=12))]
            kpi_cells = [card([[[Paragraph(esc(name, 60), style("kn", size=10.5, color=MUTED, spaceAfter=6)),
                                 Paragraph(f'{esc(now, 24)} <font name="Inter-Regular" color="#6b6f76">→</font> <font color="#008650">{esc(target, 24)}</font>', style("kv", "SemiBold", 17, 21))]]],
                              padding=14, radius=14) for name, now, target in report["kpis"]]
            story += grid_of(kpi_cells, 4, 10)

    # 5. Closing page
    story += [NextPageTemplate("closing"), PageBreak()]
    people = []
    if report["creator"]:
        people.append(f"Prepared by <b>{esc(report['creator'], 80)}</b>")
    if report["manager"]:
        people.append(f"Reporting manager: <b>{esc(report['manager'], 80)}</b>")
    meta = "  ·  ".join(part for part in (report["version_label"], f"{report['report_date']:%d %b %Y}") if part)
    lines = []
    if people:
        lines.append(Paragraph("  ·  ".join(people), style("cp", size=12, leading=17, color=white, spaceAfter=6)))
    lines.append(Paragraph(f"{meta}  ·  This report reflects the AuditPulse record for {esc(report['client'], 80)}.", style("cp2", size=11, leading=15, color=HexColor("#c1c1c1"), spaceAfter=10)))
    lines.append(Paragraph(f'<a href="{report["app_url"]}" color="#03d5b2">AuditPulse</a> is a product of <a href="{report["ve_url"]}" color="#03d5b2">Virtual Employee</a>  ·  '
                           f'<a href="{report["ve_url"]}" color="#03d5b2">virtualemployee.com</a>', style("cp3", "Medium", 11.5, 16, color=white)))
    story += [Paragraph("NEXT STEP", style("ce", "SemiBold", 10.5, color=BRAND, spaceAfter=10)),
              Paragraph("Prepared by Virtual Employee", style("ch", "SemiBold", 30, 34, color=white, spaceAfter=10)),
              Paragraph("Our team can take this plan from findings to results. Let's agree the first 30 days together.", style("cl", "Medium", 15, 20, color=HexColor("#c1c1c1"), spaceAfter=28)),
              card([[lines]], bg=HexColor("#22282f"), border=HexColor("#3a424b"), padding=22, radius=18)]
    doc.build(story)
    return buffer.getvalue()


def image_reader(data):
    return _image_reader(data)
