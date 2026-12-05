"""The Coffee Hour schedule as a PDF.

One row per upcoming Sunday: the date, who serves and the fasting guidance,
so whoever holds the printout knows what may be brought. The site's blue
palette, hairlines and no ornament.

Reportlab's built-in fonts have no Cyrillic, so a DejaVu font is registered:
the copy shipped with the commemorations app first, then a system one; only
if neither exists does the PDF fall back to Helvetica (and Russian text would
print as boxes — logged, never an error).
"""

import logging
from html import escape
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

logger = logging.getLogger(__name__)

DEEP = colors.HexColor("#15375f")
NAVY = colors.HexColor("#1d4470")
TINT = colors.HexColor("#eef4fa")
LINE = colors.HexColor("#cfe0ef")
INK = colors.HexColor("#444444")
MUTED = colors.HexColor("#666666")

REGULAR = "MinistriesSerif"
BOLD = "MinistriesSerif-Bold"

_FONT_CANDIDATES = [
    (Path(settings.BASE_DIR) / "commemorations" / "fonts" / "DejaVuSerif.ttf",
     Path(settings.BASE_DIR) / "commemorations" / "fonts" / "DejaVuSerif-Bold.ttf"),
    (Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"),
     Path("/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf")),
    (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
     Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
]


def _fonts():
    """(regular, bold) font names usable for Cyrillic text."""
    if REGULAR in pdfmetrics.getRegisteredFontNames():
        return REGULAR, BOLD
    for regular, bold in _FONT_CANDIDATES:
        if regular.exists() and bold.exists():
            pdfmetrics.registerFont(TTFont(REGULAR, str(regular)))
            pdfmetrics.registerFont(TTFont(BOLD, str(bold)))
            pdfmetrics.registerFontFamily(REGULAR, normal=REGULAR, bold=BOLD)
            return REGULAR, BOLD
    logger.warning("No Cyrillic TTF found for the Coffee Hour PDF; using Helvetica.")
    return "Helvetica", "Helvetica-Bold"


def render_coffee_schedule_pdf(ministry, weeks, generated_on=None):
    """``weeks`` are ``coffee_hour.build_weeks`` blocks; returns PDF bytes."""
    from . import coffee_hour as coffee
    from .notify import _parish_name

    regular, bold = _fonts()
    generated_on = generated_on or timezone.localdate()
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=letter,
        leftMargin=0.6 * inch, rightMargin=0.6 * inch,
        topMargin=0.5 * inch, bottomMargin=0.55 * inch,
        title=_("График трапезы"), author=_parish_name(),
    )
    title = ParagraphStyle("t", fontName=bold, fontSize=17, leading=21,
                           alignment=TA_CENTER, textColor=DEEP, spaceAfter=2)
    subtitle = ParagraphStyle("s", fontName=regular, fontSize=10, leading=13,
                              alignment=TA_CENTER, textColor=MUTED, spaceAfter=12)
    small = ParagraphStyle("sm", fontName=regular, fontSize=8.5, leading=11, textColor=INK)
    cell = ParagraphStyle("c", fontName=regular, fontSize=9, leading=12, textColor=INK)
    head = ParagraphStyle("h", parent=cell, fontName=bold, textColor=colors.white)
    date_cell = ParagraphStyle("d", parent=cell, fontName=bold, textColor=NAVY)

    story = [
        Paragraph(escape(_parish_name()), title),
        Paragraph(escape(_("{ministry}: график дежурств").format(ministry=ministry.name)), subtitle),
    ]
    duty_lines = "<br/>".join(f"{i}. {escape(text)}" for i, text in enumerate(coffee.duties(), 1))
    intro = Table([[
        Paragraph(f"<b>{escape(_('Что делают дежурные'))}</b><br/>{duty_lines}", small),
        Paragraph(f"<b>{escape(_('Составлено'))}</b><br/>{generated_on:%d.%m.%Y}", small),
    ]], colWidths=[5.05 * inch, 2.25 * inch])
    intro.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), TINT),
        ("BOX", (0, 0), (-1, -1), 0.5, LINE),
        ("LINEABOVE", (0, 0), (-1, 0), 1.5, NAVY),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story += [intro, Spacer(1, 12)]

    rows = [[Paragraph(escape(_("Воскресенье")), head), Paragraph(escape(_("Дежурят")), head),
             Paragraph(escape(_("Пост")), head)]]
    for week in weeks:
        names = ", ".join(week["names"]) or (week["entry"].team_label if week["entry"] else "")
        fasting = week["fasting"]
        fasting_text = (f"<b>{escape(fasting['label'])}</b><br/>{escape(fasting['note'])}"
                        if fasting["is_fast"] else escape(fasting["label"]))
        rows.append([
            Paragraph(escape(coffee.ru_date(week["sunday"])), date_cell),
            Paragraph(escape(names or "—"), cell),
            Paragraph(fasting_text, cell),
        ])
    if len(rows) == 1:
        rows.append([Paragraph("—", cell), Paragraph(escape(_("График пока не составлен.")), cell),
                     Paragraph("—", cell)])
    table = Table(rows, colWidths=[1.45 * inch, 2.75 * inch, 3.1 * inch], repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("GRID", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]
    for index in range(2, len(rows), 2):
        style.append(("BACKGROUND", (0, index), (-1, index), TINT))
    table.setStyle(TableStyle(style))
    story.append(table)
    doc.build(story)
    return buffer.getvalue()


def coffee_schedule_pdf_response(ministry, weeks, generated_on=None):
    pdf = render_coffee_schedule_pdf(ministry, weeks, generated_on)
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'attachment; filename="coffee-hour-schedule.pdf"'
    return response
