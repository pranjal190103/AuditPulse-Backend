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
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Flowable, Frame, KeepTogether, NextPageTemplate, PageBreak,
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

# Contact details for the last page (from the marketing team)
CONTACT_EMAIL = "sales@virtualemployee.com"
CONTACT_PHONES = [("USA", "+1 772 222 3505", "+17722223505"), ("Canada", "+1 772 222 3505", "+17722223505"),
                  ("UK", "+44 1691 887766", "+441691887766"), ("Australia", "+61 340 541 697", "+61340541697")]

# Scoring key (agreed with the marketing team)
SCORE_BANDS = [  # two bands since v3.5
    ("70+", "Good", "The basics work and only small fixes are left."),
    ("0–69", "Needs work", "Clear gaps that are costing traffic or leads."),
]

PORTRAIT_RATIO = 1.3  # an image this much taller than wide sits beside its finding, not under it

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
    return ("Needs work", WARNING, WARNING_TEXT)


def card(rows, bg=white, border=BORDER, padding=18, col_widths=None, radius=14, height=None):
    table = Table(rows, colWidths=col_widths, rowHeights=[height] * len(rows) if height else None)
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


def equal_cards(contents, gap, **card_kw):
    """Cards side by side, all as tall as the tallest one, content at the top left.

    contents: one list of flowables per card (None = empty slot), or (flowables, extra card options).
    """
    count = len(contents)
    width = (CONTENT_W - (count - 1) * gap) / count
    items = [(None, {}) if item is None else item if isinstance(item, tuple) else (item, {}) for item in contents]
    height = 0
    for flow, extra in items:
        if flow is not None:
            height = max(height, card([[flow]], col_widths=[width], **{**card_kw, **extra}).wrap(width, 10000)[1])
    cells = [card([[flow]], col_widths=[width], height=height, **{**card_kw, **extra}) if flow is not None else "" for flow, extra in items]
    return row_of(cells, gap)


def finding_card(st, finding, width, number=None, min_height=0):
    """One finding with its proof and reasons: problem, evidence, business impact, why it matters, action.

    Built as rows so a long finding can continue on the next page.
    """
    label, bg, fg = PRIORITY.get(finding["priority"], PRIORITY["medium"])
    pill = Pill(label, bg, fg)
    label_style = style("flabel", "SemiBold", 9.5, 12, color=TEAL, spaceAfter=2)
    text_style = style("ftext", size=10.5, leading=14.5, color=MUTED)

    def part(title, text):
        return [Paragraph(title.upper(), label_style), Paragraph(esc(text, 1500), text_style)] if text else None

    inner = width - 28
    title = (f"{number}. " if number else "") + esc(finding["title"], 200)
    title_row = Table([[Paragraph(title, st["card_title"]), pill]], colWidths=[inner - pill.w - 12, pill.w + 12])
    title_row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT")]))
    rows = [[title_row, ""]]
    spans = [0]
    problem = part("Problem", finding["problem"])
    if problem:
        rows.append([problem, ""])
        spans.append(len(rows) - 1)
    for left, right in ((part("Evidence", finding["evidence"]), part("Business impact", finding["impact"])),
                        (part("Why it matters", finding["why"]), part("Recommended action", finding["action"]))):
        if left and right:
            rows.append([left, right])
        elif left or right:
            rows.append([left or right, ""])
            spans.append(len(rows) - 1)
    def build(filler=0):
        body = rows + ([[Spacer(1, filler), ""]] if filler else [])
        table = Table(body, colWidths=[width / 2, width / 2], splitByRow=1)
        table.setStyle(TableStyle(commands + ([("SPAN", (0, len(rows)), (1, len(rows))), ("TOPPADDING", (0, len(rows)), (-1, len(rows)), 0)] if filler else [])))
        return table

    commands = [
        ("BACKGROUND", (0, 0), (-1, -1), white), ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
        ("ROUNDEDCORNERS", [14, 14, 14, 14]), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 14), ("RIGHTPADDING", (0, 0), (-1, -1), 14),
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, 0), 14), ("BOTTOMPADDING", (0, -1), (-1, -1), 14),
    ]
    if len(rows) > 1:
        commands.append(("LINEBELOW", (0, 0), (-1, 0), 0.6, BORDER))
        commands.append(("TOPPADDING", (0, 1), (-1, 1), 12))
    for index in spans:
        commands.append(("SPAN", (0, index), (1, index)))
    if len(rows) > 1:
        # Never leave a card's title alone at the bottom of a page.
        commands.append(("NOSPLIT", (0, 0), (-1, 1)))
    table = build()
    if min_height:
        # stretch the card to the height of the image beside it (an empty last row)
        extra = min_height - table.wrap(width, 100000)[1]
        if extra > 1:
            table = build(extra)
            # the empty row brings its own padding: measure again and trim, so both bottoms line up exactly
            over = table.wrap(width, 100000)[1] - min_height
            if abs(over) > 0.5 and extra - over > 1:
                table = build(extra - over)
    # Short cards move to the next page in one piece; very long ones still split.
    return KeepTogether([table])


INFO_CARD = {"bg": INFO_LIGHT, "border": HexColor("#b9c3ee"), "radius": 16}


def info_content(title, items, numbered=False, limit=300):
    head = Paragraph(title, style("infoh", "SemiBold", 13, 17, color=INFO_HOVER, spaceAfter=6))
    line_style = style("infoli", size=11, leading=15.5, color=INK, spaceAfter=3)
    # plain text (no bullets) unless the box is a numbered list
    return [head] + [Paragraph(f"{index}. {esc(item, limit)}" if numbered else esc(item, limit), line_style)
                     for index, item in enumerate(items, start=1)]


def info_box(title, items, numbered=False, padding=18, limit=300):
    return card([[info_content(title, items, numbered, limit)]], padding=padding, **INFO_CARD)


class EvidenceShot(Flowable):
    """A screenshot in a rounded frame with its label and note underneath.

    It shrinks to fit the space left on the page, but never below MIN_HEIGHT;
    when even that doesn't fit, it moves to the next page at full size.
    """

    MIN_HEIGHT = 230
    PAD = 8

    def __init__(self, image, max_w, max_h, fixed=False):
        super().__init__()
        self.fixed = fixed  # True: never shrink to squeeze onto a page; move to the next page instead
        self.reader = image["reader"]
        self.max_w, self.max_h = max_w, max_h
        self.caption = []
        if image.get("label"):
            self.caption.append(Paragraph(esc(image["label"], 160), style("cap", "SemiBold", 10.5, 14, color=INK, alignment=1)))
        if image.get("notes"):
            self.caption.append(Paragraph(esc(image["notes"], 400), style("capn", size=10, leading=13.5, color=SUBTLE, alignment=1)))
        self.hAlign = "CENTER"

    def _caption_height(self, width):
        return sum(par.wrap(width, 1000)[1] for par in self.caption) + (6 if self.caption else 0)

    def wrap(self, avail_w, avail_h):
        iw, ih = self.reader.getSize()
        self.width = min(self.max_w, avail_w)
        inner = self.width - 2 * self.PAD
        self.caption_h = self._caption_height(inner)
        room = avail_h - self.caption_h - 2 * self.PAD - 2
        full = min(inner / iw, (self.max_h - self.caption_h - 2 * self.PAD) / ih)
        scale = min(full, room / ih) if room >= self.MIN_HEIGHT and not self.fixed else full
        self.img_w, self.img_h = iw * scale, ih * scale
        # the frame hugs the picture (no empty strip beside a narrow image); the flowable is centred
        frame_w = min(self.width, max(self.img_w + 2 * self.PAD, 260))
        if frame_w < self.width:
            self.width = frame_w
            self.caption_h = self._caption_height(self.width - 2 * self.PAD)
        self.height = self.img_h + self.caption_h + 2 * self.PAD
        return self.width, self.height

    def is_portrait(self):
        iw, ih = self.reader.getSize()
        return ih >= iw * PORTRAIT_RATIO

    def draw(self):
        canvas = self.canv
        canvas.setStrokeColor(BORDER)
        canvas.setFillColor(white)
        canvas.setLineWidth(0.8)
        canvas.roundRect(0, 0, self.width, self.height, 12, stroke=1, fill=1)
        canvas.drawImage(self.reader, (self.width - self.img_w) / 2, self.height - self.PAD - self.img_h, self.img_w, self.img_h, mask="auto")
        y = self.height - self.PAD - self.img_h - 6
        for par in self.caption:
            _, h = par.wrap(self.width - 2 * self.PAD, 1000)
            y -= h
            par.drawOn(canvas, self.PAD, y)


CRAWL_STATS = [("indexed", "Pages indexed"), ("excluded", "Pages excluded"), ("broken_links", "Broken links"),
               ("redirect_chains", "Redirect chains"), ("duplicate_titles", "Duplicate titles"), ("duplicate_meta", "Duplicate meta descriptions")]


def stat_card(label, value):
    """The text of a small number card; laid out with equal_cards so a row lines up."""
    return [Paragraph(esc(label, 60), style("stl", size=10.5, leading=13.5, color=MUTED, spaceAfter=6)),
            Paragraph(esc(value, 40), style("stv", "SemiBold", 20, 24))]


def data_table(headings, rows, widths):
    body = [[Paragraph(text, style("dth", "SemiBold", 10.5, 14)) for text in headings]]
    for row in rows:
        body.append([Paragraph(esc(value, 200) or "—", style("dtd", "Medium" if index == 0 else "Regular", 10.5, 14, color=INK if index == 0 else MUTED))
                     for index, value in enumerate(row)])
    table = Table(body, colWidths=[CONTENT_W * width for width in widths], repeatRows=1)
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                               ("LEFTPADDING", (0, 0), (-1, -1), 14), ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
                               ("ROUNDEDCORNERS", [12, 12, 12, 12]), ("BACKGROUND", (0, 0), (-1, 0), HexColor("#f6f7f7"))]))
    return table


CHECK_PILLS = {"pass": ("Pass", SUCCESS, white), "partly": ("Partly", WARNING, WARNING_TEXT), "fail": ("Fail", DANGER, white)}
SCORING_METHOD = ["Each area is checked against its score checks: Pass, Partly or Fail.",
                  "An open High or Critical finding caps the area at 69, so it can't show as Good.",
                  "Overall score is the average of the scored areas."]


def finding_block(st, finding, number, heading=None):
    """A finding with its own images, kept on the same page.

    Tall (portrait) image: beside the card, and the card stretches to the image's height.
    Wide image: right under the card. If they don't fit on what is left of the page, both move to the next one.
    """
    images = [image for image in finding.get("images", []) if image.get("reader")][:MAX_IMAGES_PER_AREA]
    head = [heading] if heading is not None else []
    head_h = (heading.wrap(CONTENT_W, BODY_H)[1] + 8) if heading is not None else 0
    room = BODY_H - head_h - 40  # slack for the gap before the block, so a full-page block never skips a page
    if not images:
        return [KeepTogether(head + list(finding_card(st, finding, CONTENT_W, number)._content)), Spacer(1, 16)]
    first, rest = images[0], images[1:]
    flow = None
    if EvidenceShot(first, CONTENT_W, room).is_portrait():
        image_w, gap = CONTENT_W * 0.34, 16
        card_w = CONTENT_W - image_w - gap
        shot = EvidenceShot(first, image_w, room, fixed=True)
        shot_h = shot.wrap(image_w, room)[1]
        if finding_card(st, finding, card_w, number)._content[0].wrap(card_w, 100000)[1] <= room:
            card = finding_card(st, finding, card_w, number, min_height=shot_h)._content[0]
            row = Table([[card, shot]], colWidths=[card_w + gap, image_w])
            row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                     ("RIGHTPADDING", (0, 0), (0, 0), gap), ("RIGHTPADDING", (1, 0), (1, 0), 0),
                                     ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
            flow = [KeepTogether(head + [row])]
    if flow is None:
        card = finding_card(st, finding, CONTENT_W, number)._content[0]
        card_h = card.wrap(CONTENT_W, 100000)[1]
        room_left = room - card_h - 8
        if room_left >= EvidenceShot.MIN_HEIGHT:
            flow = [KeepTogether(head + [card, Spacer(1, 8), EvidenceShot(first, CONTENT_W, room_left, fixed=True)])]
        else:  # a very long finding: the image follows straight after it
            flow = [KeepTogether(head + [card]), Spacer(1, 8), EvidenceShot(first, CONTENT_W, BODY_H - 40)]
    for image in rest:
        flow += [Spacer(1, 8), EvidenceShot(image, CONTENT_W, BODY_H - 40)]
    return flow + [Spacer(1, 16)]


def checks_table(area):
    """The checks behind an area's score, with each result, then the area's score."""
    rows = [[Paragraph(text, style("ckh", "SemiBold", 10.5, 14)) for text in ("Score check", "Result")]]
    for index, check in enumerate(area["checks"], start=1):
        label, bg, fg = CHECK_PILLS.get(check["result"], ("Not checked", BORDER, INK))
        rows.append([Paragraph(f"{index}. {esc(check['label'], 160)}", style("ckl", size=10.5, leading=14)), Pill(label, bg, fg)])
    score = f"{area['score']}/100" if area["score"] is not None else "—"
    rows.append([Paragraph("Score" + (" (capped at 69: open High or Critical finding)" if area["score_capped"] else ""), style("ckt", "SemiBold", 10.5, 14)),
                 Paragraph(score, style("ckts", "SemiBold", 10.5, 14))])
    table = Table(rows, colWidths=[CONTENT_W * 0.80, CONTENT_W * 0.20])
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                               ("LEFTPADDING", (0, 0), (-1, -1), 14), ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
                               ("ROUNDEDCORNERS", [12, 12, 12, 12]), ("BACKGROUND", (0, 0), (-1, 0), HexColor("#f6f7f7")),
                               ("BACKGROUND", (0, -1), (-1, -1), HexColor("#f6f7f7"))]))
    return KeepTogether([table])


def competitor_table(competitors):
    head = [Paragraph(text, style("cth", "SemiBold", 11)) for text in ("Competitor", "Website", "Comparison notes")]
    rows = [head]
    for competitor in competitors:
        url = competitor["url"]
        link = f'<a href="{escape(url)}" color="#007982">{esc(url.split("//", 1)[-1].rstrip("/"), 60)}</a>' if url.startswith(("http://", "https://")) else esc(url, 60)
        rows.append([Paragraph(esc(competitor["name"], 80), style("ctn", "SemiBold", 11.5, 15)),
                     Paragraph(link or "—", style("ctu", size=10.5, leading=14)),
                     Paragraph(esc(competitor["notes"], 900) or "—", style("ctx", size=10.5, leading=14.5, color=MUTED))])
    table = Table(rows, colWidths=[CONTENT_W * 0.22, CONTENT_W * 0.22, CONTENT_W * 0.56], repeatRows=1)
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                               ("LEFTPADDING", (0, 0), (-1, -1), 16), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                               ("BOX", (0, 0), (-1, -1), 0.8, BORDER), ("ROUNDEDCORNERS", [14, 14, 14, 14]),
                               ("BACKGROUND", (0, 0), (-1, 0), HexColor("#f6f7f7"))]))
    return table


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
    long_title = len(report["audit_type"]) > 40
    title = Paragraph(esc(report["audit_type"], 120), style("covertitle", "SemiBold", 34 if long_title else 44, 38 if long_title else 48, color=white))
    _, title_h = title.wrap(PAGE_W * 0.44, 260)
    title.drawOn(canvas, x, PAGE_H - 150 - title_h)
    y = PAGE_H - 150 - title_h
    if report.get("description"):  # the auditor's short description, right under the title
        desc = Paragraph(esc(report["description"], 300), style("coverdesc", size=13, leading=18, color=HexColor("#7fe3c8")))
        _, desc_h = desc.wrap(PAGE_W * 0.44, 200)
        y -= 12 + desc_h
        desc.drawOn(canvas, x, y)
    if report["cover_sub"]:
        sub = Paragraph(esc(report["cover_sub"], 200), style("coversub", size=15, leading=21, color=HexColor("#e1e1e1")))
        _, sub_h = sub.wrap(PAGE_W * 0.44, 200)
        sub.drawOn(canvas, x, y - 20 - sub_h)
    canvas.setFont("Inter-Medium", 12)
    canvas.setFillColor(BRAND)
    canvas.drawString(x, 150, "Prepared for:")
    canvas.setFillColor(white)
    canvas.setFont("Inter-SemiBold", 15)
    canvas.drawString(x, 128, report["client"][:60])
    line_y = 109
    if report.get("industry"):
        canvas.setFillColor(HexColor("#9fb5b2"))
        canvas.setFont("Inter-Regular", 12)
        canvas.drawString(x, line_y, report["industry"][:60])
        canvas.setFillColor(white)
        line_y -= 18
    if report["domain"]:
        canvas.setFont("Inter-Regular", 12)
        canvas.drawString(x, line_y, report["domain"][:60] + "  ↗")
        canvas.linkURL(report["website"], (x, line_y - 5, x + pdfmetrics.stringWidth(report["domain"][:60] + "  ↗", "Inter-Regular", 12), line_y + 11), relative=0)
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
    not_scored = ("Not scored", BORDER, INK)

    # 1. Top opportunities (1 to 3 boxes, one row) + Business Objective (+ the optional summary)
    page2_start = len(story)
    opportunities = report["opportunities"]
    if opportunities:
        names = [item["title"] for item in opportunities]
        joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        count = len(opportunities)
        story += section_head(st, "Top Opportunities", f"{count} Clear Opportunit{'y' if count == 1 else 'ies'} to Improve", f"The biggest gaps are in {joined}.")
        cells = []
        for index, item in enumerate(opportunities, start=1):
            urgent = item["priority"] in ("critical", "high")
            _, bg, fg = PRIORITY[item["priority"]]
            issues = item["count"]
            cells.append(([Paragraph(f"{index:02d}", style("num", "Medium", 11, color=SUBTLE, spaceAfter=6)),
                           Paragraph(esc(item["title"], 60), style("opt", "SemiBold", 17, 21, spaceAfter=6)),
                           Paragraph(esc(item["desc"], 110), style("optd", size=12, leading=16, color=MUTED, spaceAfter=12)),
                           Pill(f"{issues} issue{'s' if issues != 1 else ''}: {item['mix']}", bg, fg)],
                          {"bg": DANGER_LIGHT if urgent else WARNING_LIGHT, "border": HexColor("#efb9b9") if urgent else WARNING}))
        story.append(equal_cards(cells + [None] * (3 - len(cells)), 14, padding=16, radius=18))
    else:
        story += section_head(st, audit_type, "Overview", report["goal"] or "No findings have been recorded for this audit yet.")
    # Business Objective always shows; the optional summary goes under it (both full width), not instead of it.
    if opportunities and report["goal"]:
        story += [Spacer(1, 18), info_box("Business Objective", [report["goal"]], limit=1200)]
    summary_box = info_box("What Does This Mean?", [report["summary"]], limit=1200) if report["summary"] else None
    if summary_box is not None:
        # On this page if it fits; otherwise at the top of the Scope page, so no page is left almost empty
        used = sum(flow.wrap(CONTENT_W, BODY_H)[1] + flow.getSpaceBefore() + flow.getSpaceAfter() for flow in story[page2_start:])
        if used + 14 + summary_box.wrap(CONTENT_W, BODY_H)[1] <= BODY_H - 24:
            story += [Spacer(1, 14), summary_box]
            summary_box = None

    # 2. Scope & Method + scoring key (after the summary, when the summary didn't fit on page 2)
    story.append(PageBreak())
    compact = summary_box is not None  # sharing the page with the summary: a slightly tighter layout so both fit
    if compact:
        story += [summary_box, Spacer(1, 14)]
    scope = report["scope"]
    scope_head = section_head(st, f"{audit_type} / Scope & Method", "Scope & Method",
                              None if compact else "What this audit looked at, the data it used and how areas are scored.")
    missing = '<font color="#b81414">Not provided</font>'
    label_style = style("scl", "SemiBold", 9.5, 12, color=TEAL, spaceAfter=3)
    value_style = style("scv", "Medium", 11.5, 15.5, color=INK, spaceAfter=8 if compact else 12)
    left = [Paragraph("TARGET MARKETS", label_style), Paragraph(esc(scope["markets"], 300) or missing, value_style),
            Paragraph("DATA SOURCES & TOOLS", label_style), Paragraph(esc(", ".join(scope["tools"]), 400) or missing, value_style),
            Paragraph("DATE RANGE ANALYSED", label_style), Paragraph(esc(scope["date_range"]) or missing, value_style),
            Paragraph("AREAS AUDITED", label_style), Paragraph(esc(", ".join(scope["areas"]), 600) or "—", value_style)]
    if scope["not_covered"]:
        left.append(Paragraph("NOT COVERED IN THIS AUDIT", label_style))
        for item in scope["not_covered"]:
            left.append(Paragraph(f"<b>{esc(item['title'], 80)}</b>" + (f" — {esc(item['reason'], 240)}" if item["reason"] else ""), style("scn", size=11, leading=15, color=MUTED, spaceAfter=4)))
    band_rows = []
    for band, label, meaning in SCORE_BANDS:
        _, bg, fg = score_pill({"Good": 80, "Needs work": 50}[label])
        band_rows.append([Paragraph(band, style("sb", "SemiBold", 12, 16)), Pill(label, bg, fg), Paragraph(meaning, style("sm", size=10.5, leading=14, color=MUTED))])
    bands = Table(band_rows, colWidths=[62, 88, CONTENT_W * 0.42 - 150 - 36])
    bands.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 6),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER)]))
    method = [Paragraph(line, style(f"ska{index}", "Medium" if index == 0 else "Regular", 10.5, 14, color=INK, spaceBefore=8 if index == 0 else 3))
              for index, line in enumerate(SCORING_METHOD)]
    key = card([[[Paragraph("How Areas Are Scored", style("skh", "SemiBold", 14, 18, color=INFO_HOVER, spaceAfter=8)), bands] + method]],
               bg=INFO_LIGHT, border=HexColor("#b9c3ee"), padding=18, radius=16)
    columns = Table([[left, key]], colWidths=[CONTENT_W * 0.56, CONTENT_W * 0.44])
    columns.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 24), ("RIGHTPADDING", (1, 0), (1, 0), 0)]))
    # the Scope heading never stays behind alone; "How Areas Are Scored" is never split
    story.append(KeepTogether(scope_head + [columns]))

    # 3. One section per area: notes, benchmark, score checks, screenshots, findings (each with its own images), competitors
    note_style = style("areanote", "Regular", 12, 17, color=MUTED, spaceAfter=10)
    for number, area in enumerate(report["areas"], start=1):
        # each area starts on a new page unless there is still good room on the current one
        story += [PageBreak()] if number == 1 else [CondPageBreak(BODY_H * 0.4), Spacer(1, 24)]
        pill = score_pill(area["score"])
        pill = (f"{area['score']}/100 · {pill[0]}",) + pill[1:] if pill else not_scored
        top = section_head(st, f"{audit_type} / Area {number:02d}", area["title"], None, pill=pill)
        images = area["images"][:MAX_IMAGES_PER_AREA]
        if area["notes"]:
            top.append(Paragraph(esc(area["notes"], 3000), note_style))
        if area["benchmark"]:
            top += [info_box("Benchmark", [area["benchmark"]], limit=1500, padding=14), Spacer(1, 10)]
        if area["checks"]:
            top += [checks_table(area), Spacer(1, 14)]
        # the area heading stays on the same page as its benchmark and score table (if they fit on one page)
        top = [part for flow in top for part in (flow._content if isinstance(flow, KeepTogether) else [flow])]  # no nested blocks
        top_h = sum(flow.wrap(CONTENT_W, BODY_H)[1] for flow in top)
        story += [KeepTogether(top)] if top_h < BODY_H - 40 else top
        if images:
            heading = Paragraph("Evidence", style("evh", "SemiBold", 15, 20, spaceAfter=8))
            shots = [EvidenceShot(image, CONTENT_W, BODY_H - 40) for image in images]
            # start the evidence block only if a readable screenshot still fits under its heading
            story += [CondPageBreak(EvidenceShot.MIN_HEIGHT + 60), heading, shots[0]]
            for shot in shots[1:]:
                story += [Spacer(1, 12), shot]
            story.append(Spacer(1, 16))
        if area["findings"]:
            count = len(area["findings"])
            heading = Paragraph(f"{count} Finding{'s' if count != 1 else ''}", style("fh", "SemiBold", 15, 20, spaceAfter=8))
            for index, finding in enumerate(area["findings"]):
                # the "N Findings" heading always moves with the first card; each finding keeps its images on its page
                story += finding_block(st, finding, index + 1, heading if index == 0 else None)
        else:
            story.append(Paragraph("No findings were logged for this area.", style("nof", "Medium", 11.5, 16, color=SUBTLE, spaceAfter=8)))
        if area["key"] == "competitors" and report["competitors"]:
            story += [Spacer(1, 6), KeepTogether([Paragraph("Competitors Reviewed", style("cmh", "SemiBold", 15, 20, spaceAfter=8)),
                                                  competitor_table(report["competitors"])])]

    # 4. Optional search data, only when the audit team filled it in
    research = report["research"]
    if research:
        story.append(PageBreak())
        story += section_head(st, f"{audit_type} / Search data", "Search Data", "Figures from the audit tools for the date range analysed.")
        if research.get("crawl"):
            crawl = research["crawl"]
            cells = [stat_card(label, crawl.get(key)) for key, label in CRAWL_STATS if crawl.get(key)]
            block = [Paragraph("Technical Crawl Summary", style("rch", "SemiBold", 15, 20, spaceAfter=8))]
            for start in range(0, len(cells), 3):  # three cards per row
                row = cells[start:start + 3]
                block += [equal_cards(row + [None] * (3 - len(row)), 10, padding=12, radius=14), Spacer(1, 10)]
            story.append(KeepTogether(block))
            if crawl.get("structured_data"):
                story += [Spacer(1, 8), Paragraph(f"<b>Structured data:</b> {esc(crawl['structured_data'], 300)}", style("rcs", size=11, leading=15, color=MUTED))]
            if crawl.get("notes"):
                story += [Spacer(1, 4), Paragraph(esc(crawl["notes"], 600), style("rcn", size=11, leading=15, color=MUTED))]
            story.append(Spacer(1, 18))
        if research.get("backlinks"):
            links = research["backlinks"]
            authority = links.get("authority_score", "")
            cells = [stat_card(label, links.get(key)) for key, label in (("referring_domains", "Referring domains"), ("total_backlinks", "Total backlinks")) if links.get(key)]
            if authority:
                cells.append(stat_card("Authority score" + (f" ({links['authority_source']})" if links.get("authority_source") else ""), authority))
            block = [Paragraph("Backlinks & Authority", style("rbh", "SemiBold", 15, 20, spaceAfter=8))]
            if cells:
                block.append(equal_cards(cells + [None] * (3 - len(cells)), 10, padding=12, radius=14))
            story += [CondPageBreak(140), KeepTogether(block)]
            if links.get("unnatural_links"):
                story += [Spacer(1, 8), Paragraph(f"<b>Unnatural or toxic links:</b> {esc(links['unnatural_links'], 300)}", style("rbu", size=11, leading=15, color=MUTED))]
            if links.get("notes"):
                story += [Spacer(1, 4), Paragraph(esc(links["notes"], 600), style("rbn", size=11, leading=15, color=MUTED))]
            story.append(Spacer(1, 18))
        if research.get("keywords"):
            words = research["keywords"]
            story += [CondPageBreak(140), Paragraph("Keywords", style("rkh", "SemiBold", 15, 20, spaceAfter=8))]
            if words["movers"]:
                story.append(KeepTogether([Paragraph("Biggest gains and losses", style("rkm", "SemiBold", 11.5, 15, color=MUTED, spaceAfter=6)),
                                           data_table(("Query or page", "Before", "After", "Metric"), [(row.get("item"), row.get("before"), row.get("after"), row.get("metric")) for row in words["movers"]], (0.52, 0.14, 0.14, 0.2))]))
                story.append(Spacer(1, 12))
            if words["rankings"]:
                story.append(KeepTogether([Paragraph("Rankings for priority keywords", style("rkr", "SemiBold", 11.5, 15, color=MUTED, spaceAfter=6)),
                                           data_table(("Keyword", "Position", "Ranking page"), [(row.get("keyword"), row.get("position"), row.get("page")) for row in words["rankings"]], (0.4, 0.14, 0.46))]))
                story.append(Spacer(1, 12))
            if words["notes"]:
                story.append(Paragraph(esc(words["notes"], 600), style("rkn", size=11, leading=15, color=MUTED)))

    # 5. Named competitors (only when the audit has no Market & competitors area to hold them)
    if report["competitors"] and not any(area["key"] == "competitors" for area in report["areas"]):
        story.append(PageBreak())
        story += section_head(st, f"{audit_type} / Market & competitors", "Competitors Reviewed",
                              "The competitors this audit compared against, and what the team noted for each.")
        story.append(competitor_table(report["competitors"]))

    # 6. Current performance + scorecard (kept on one page)
    story.append(PageBreak())
    story += section_head(st, f"{audit_type} / Scorecard", "Current Performance", None)[:2] + [Spacer(1, 8)]
    stat_cells = []
    for label, value, pill, note in report["stats"]:
        content = [Paragraph(label, style("sl", size=10.5, color=MUTED, spaceAfter=4))]
        if pill:
            value_row = Table([[Paragraph(value, style("sv2", "SemiBold", 20, 23)), Pill(*pill)]], hAlign="LEFT")
            value_row.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 8), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
            content.append(value_row)
        else:
            content.append(Paragraph(value, style("sv", "SemiBold", 20, 23)))
        if note:
            content.append(Paragraph(esc(note, 80), style("snote", size=9, leading=11.5, color=SUBTLE, spaceBefore=3)))
        stat_cells.append(content)
    # equal height, content at the top left
    story += [equal_cards(stat_cells, 10, padding=9, radius=14), Spacer(1, 14)]
    if report["scorecard"]:
        rows = [[Paragraph(text, style("th", "SemiBold", 11)) for text in ("Area", "Score", "Rating", "Findings", "Most urgent")]]
        for area in report["scorecard"]:
            if area.get("not_covered"):
                name = [Paragraph(esc(area["title"], 70), style("td", "Medium", 11, color=SUBTLE))]
                if area.get("reason"):
                    name.append(Paragraph(esc(area["reason"], 160), style("tdr", size=9.5, leading=12.5, color=SUBTLE)))
                rows.append([name, Paragraph("—", style("td2", size=11, color=SUBTLE)), Pill("Not covered in this audit", BORDER, INK),
                             Paragraph("—", style("td3", size=11, color=SUBTLE)), Paragraph("—", style("td5", size=11, color=SUBTLE))])
                continue
            pill = score_pill(area["score"])
            urgent = PRIORITY.get(area["top_priority"]) if area["top_priority"] else None
            rows.append([Paragraph(esc(area["title"], 70), style("td", "Medium", 11)),
                         Paragraph(f"{area['score']}/100" if area["score"] is not None else "—", style("td2", size=11)),
                         Pill(*pill) if pill else Pill(*not_scored),
                         Paragraph(str(area["finding_count"]), style("td3", size=11)),
                         Pill(*urgent) if urgent else Paragraph("—", style("td5", size=11, color=SUBTLE))])
        table = Table(rows, colWidths=[CONTENT_W * width for width in (0.32, 0.1, 0.24, 0.1, 0.24)], repeatRows=1)
        table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                   ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                                   ("LEFTPADDING", (0, 0), (-1, -1), 18), ("BOX", (0, 0), (-1, -1), 0.8, BORDER), ("ROUNDEDCORNERS", [14, 14, 14, 14])]))
        story.append(KeepTogether([Paragraph("How Each Area Scored", style("sub0", "SemiBold", 15, 19, spaceAfter=8)), table]))

    # 7. Roadmap: each phase with its actions, owner and expected outcome; then the 90-day targets
    if report["roadmap"] or report["kpis"]:
        story.append(PageBreak())
        story += section_head(st, f"{audit_type} / Roadmap", "From Audit Findings to Growth",
                              "A 90-day plan in three phases, with an owner for each action." if report["roadmap"] else "Targets for the next 90 days.")
        for group in report["roadmap"]:
            head = Table([[Paragraph(esc(group["heading"], 40).upper(), style("ph", "SemiBold", 10, color=INFO_HOVER)),
                           Paragraph(esc(group["title"], 60), style("pt", "SemiBold", 14, 18))]], colWidths=[CONTENT_W * 0.2, CONTENT_W * 0.8])
            head.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            if group["items"]:
                rows = [[Paragraph(text, style("rh", "SemiBold", 10, color=SUBTLE)) for text in ("Action and expected outcome", "Owner")]]
                for item in group["items"]:
                    action = [Paragraph(esc(item["title"], 200), style("ra", "SemiBold", 11.5, 15))]
                    if item["detail"]:
                        action.append(Paragraph(esc(item["detail"], 700), style("rd", size=10.5, leading=14, color=MUTED, spaceBefore=3)))
                    rows.append([action, Paragraph(esc(item["owner"], 120) or "—", style("ro", size=10.5, leading=14, color=MUTED))])
                table = Table(rows, colWidths=[CONTENT_W * 0.74, CONTENT_W * 0.26], repeatRows=1)
                table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                           ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                                           ("LEFTPADDING", (0, 0), (-1, -1), 16), ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
                                           ("ROUNDEDCORNERS", [12, 12, 12, 12]), ("BACKGROUND", (0, 0), (-1, 0), HexColor("#f6f7f7"))]))
                # The phase flows straight on from what is above it and may continue on the next page (the header
                # row repeats). Only the phase title, the header row and the first action are kept together, so a
                # title is never left alone and no page is left half empty.
                table.wrap(CONTENT_W, BODY_H)
                needed = head.wrap(CONTENT_W, BODY_H)[1] + sum(table._rowHeights[:2]) + 6
                story += [CondPageBreak(needed), head, table, Spacer(1, 14)]
            else:
                story += [head, Paragraph("No actions planned for this phase yet.", style("re", "Medium", 11, color=SUBTLE, spaceAfter=14))]
        if report["kpis"]:
            rows = [[Paragraph(text, style("kh", "SemiBold", 11)) for text in ("Metric", "Baseline", "Target", "Unit / timeframe")]]
            for kpi in report["kpis"]:
                rows.append([Paragraph(esc(kpi["name"], 100), style("kn", "Medium", 11, 15)),
                             Paragraph(esc(kpi["baseline"], 40), style("kb", size=11, leading=15)),
                             Paragraph(esc(kpi["target"], 40), style("kt", "SemiBold", 11, 15, color=SUCCESS)),
                             Paragraph(esc(kpi["unit"], 80) or "—", style("ku", size=10.5, leading=14, color=MUTED))])
            table = Table(rows, colWidths=[CONTENT_W * width for width in (0.4, 0.16, 0.16, 0.28)], repeatRows=1)
            table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -2), 0.6, BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                       ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                                       ("LEFTPADDING", (0, 0), (-1, -1), 16), ("BOX", (0, 0), (-1, -1), 0.8, BORDER),
                                       ("ROUNDEDCORNERS", [14, 14, 14, 14]), ("BACKGROUND", (0, 0), (-1, 0), HexColor("#f6f7f7"))]))
            story += [Spacer(1, 10), KeepTogether([Paragraph("Current vs. 90-Day Targets", style("sub", "SemiBold", 15, 19, spaceAfter=8)), table])]

    # 8. Closing page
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
    subject = f"{report['client']} audit: next steps".replace(" ", "%20")
    email_link = f'<a href="mailto:{CONTACT_EMAIL}?subject={subject}" color="#03d5b2">{CONTACT_EMAIL}</a>'
    phone_style = style("cph", "Medium", 12, 17, color=white, spaceAfter=4)
    phones = [Paragraph(f'<font color="#9cc3bd">{country}</font>&nbsp;&nbsp;<a href="tel:{dial}" color="#ffffff">{shown}</a>', phone_style) for country, shown, dial in CONTACT_PHONES]
    contact = card([[[Paragraph("TALK TO US", style("cte", "SemiBold", 10, color=BRAND, spaceAfter=8)),
                      Paragraph(f"Email {email_link} to agree the first 30 days.", style("cem", "Medium", 13, 18, color=white, spaceAfter=12))] + phones]],
                   bg=HexColor("#22282f"), border=HexColor("#3a424b"), padding=22, radius=18)
    record = card([[lines]], bg=HexColor("#22282f"), border=HexColor("#3a424b"), padding=22, radius=18)
    pair = Table([[contact, record]], colWidths=[CONTENT_W * 0.46, CONTENT_W * 0.54])
    pair.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 14), ("RIGHTPADDING", (1, 0), (1, 0), 0)]))
    story += [Paragraph("NEXT STEP", style("ce", "SemiBold", 10.5, color=BRAND, spaceAfter=10)),
              Paragraph("Prepared by Virtual Employee", style("ch", "SemiBold", 30, 34, color=white, spaceAfter=10)),
              Paragraph("Our team can take this plan from findings to results. Let's agree the first 30 days together.", style("cl", "Medium", 15, 20, color=HexColor("#c1c1c1"), spaceAfter=24)),
              pair]
    doc.build(story)
    return buffer.getvalue()


def image_reader(data):
    return _image_reader(data)
