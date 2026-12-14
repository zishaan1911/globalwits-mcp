"""APP Timber colours and the cell styles every report sheet shares."""

from __future__ import annotations

from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

# APP Timber brand: forest green logo, leaf green accent, grey wordmark.
FOREST = "366C30"
FOREST_DARK = "2A5426"
LEAF = "849C5A"
GREY = "A8A8A8"
INK = "1F2A1C"
MUTED = "6B6F6A"

GROUP_FILL = "E2EBD6"  # customer / supplier group rows
ZEBRA_FILL = "F6F8F2"
ACCENT_FILL = "D3E0C2"  # totals
SOFT_FILL = "EEF3E8"
BORDER_COLOR = "CBD5C0"

FONT_TITLE = Font(name="Calibri", size=16, bold=True, color="FFFFFF")
FONT_SUBTITLE = Font(name="Calibri", size=10, italic=True, color="E8EFE2")
FONT_SECTION = Font(name="Calibri", size=12, bold=True, color=FOREST)
FONT_HEADER = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
FONT_BODY = Font(name="Calibri", size=10, color=INK)
FONT_BOLD = Font(name="Calibri", size=10, bold=True, color=INK)
FONT_GROUP = Font(name="Calibri", size=11, bold=True, color=FOREST_DARK)
FONT_REPEAT = Font(name="Calibri", size=9, color=GREY)  # repeated group name on detail rows
FONT_ESTIMATE = Font(name="Calibri", size=10, italic=True, color=MUTED)
FONT_NOTE = Font(name="Calibri", size=9, italic=True, color=MUTED)
FONT_KPI = Font(name="Calibri", size=18, bold=True, color=FOREST)
FONT_KPI_LABEL = Font(name="Calibri", size=9, color=MUTED)


def solid(color: str) -> PatternFill:
    return PatternFill(start_color=color, end_color=color, fill_type="solid")


FILL_TITLE = solid(FOREST)
FILL_HEADER = solid(FOREST_DARK)
FILL_GROUP = solid(GROUP_FILL)
FILL_ZEBRA = solid(ZEBRA_FILL)
FILL_TOTAL = solid(ACCENT_FILL)
FILL_SOFT = solid(SOFT_FILL)

THIN_SIDE = Side(style="thin", color=BORDER_COLOR)
BORDER_CELL = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)
BORDER_KPI = Border(bottom=Side(style="medium", color=LEAF))

ALIGN_LEFT = Alignment(horizontal="left", vertical="center")
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center")
ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)

FMT_INT = "#,##0"
FMT_USD = "$#,##0.00"
FMT_USD0 = "$#,##0"
FMT_M3 = "#,##0.00"
FMT_PCT = "0.0%"
FMT_DATE = "yyyy-mm-dd"
