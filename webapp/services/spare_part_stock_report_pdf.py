"""A4 portrait PDF (fpdf2, real selectable text) for build_report() models."""
from fpdf import FPDF, FontFace
from fpdf.enums import TableCellFillMode

NAVY = (22, 50, 79)
GREY = (107, 119, 133)
ROW_ALT = (243, 246, 249)
AMBER_TXT, AMBER_BG = (138, 90, 0), (253, 240, 205)
RED_TXT, RED_BG = (179, 38, 30), (249, 224, 224)
GREEN_TXT, GREEN_BG = (27, 107, 47), (221, 239, 224)
MARGIN = 11.0
CONTENT_W = 210 - 2 * MARGIN
# Part, Code, Category, Stock, Unit, Minimum, Status  (sums to CONTENT_W = 188)
COL_W = (58, 26, 28, 18, 14, 18, 26)
STATUS_STYLE = {"low": (AMBER_TXT, AMBER_BG), "no_stock": (RED_TXT, RED_BG), "healthy": (GREEN_TXT, GREEN_BG)}


def _t(text):
    return str(text).encode("latin-1", "replace").decode("latin-1")


class _PDF(FPDF):
    def footer(self):
        self.set_y(-10)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(*GREY)
        self.set_x(MARGIN)
        self.cell(CONTENT_W - 20, 4, "Spare Parts inventory | Generated from live stock records")
        self.cell(20, 4, f"{self.page_no()}/{{nb}}", align="R")


def render_pdf(report, compress=True):
    pdf = _PDF(orientation="P", unit="mm", format="A4")
    pdf.set_compression(compress)
    pdf.set_margins(MARGIN, 12, MARGIN)
    pdf.set_auto_page_break(True, 16)
    pdf.alias_nb_pages()
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(*GREY)
    pdf.cell(0, 4, _t(report["title"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(*NAVY)
    pdf.cell(0, 10, _t(report["subtitle"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(60, 70, 82)
    pdf.cell(0, 5, _t("   |   ".join(f"{k}: {v}" for k, v in report["filters"])), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 5, _t("Generated: " + report["generated_at"]), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    s = report["summary"]
    cards = [("Total filtered items", s["total"], NAVY), ("Low Stock", s["low"], AMBER_TXT), ("No Stock", s["no_stock"], RED_TXT)]
    if s["healthy"]:
        cards.append(("Healthy Stock", s["healthy"], GREEN_TXT))
    w = (CONTENT_W - 3 * (len(cards) - 1)) / len(cards)
    y = pdf.get_y()
    for i, (label, value, color) in enumerate(cards):
        x = MARGIN + i * (w + 3)
        pdf.set_fill_color(238, 242, 246)
        pdf.rect(x, y, w, 15, "F")
        pdf.set_xy(x + 2.5, y + 1.5)
        pdf.set_font("Helvetica", "B", 14)
        pdf.set_text_color(*color)
        pdf.cell(w - 5, 7, str(value))
        pdf.set_xy(x + 2.5, y + 9)
        pdf.set_font("Helvetica", "", 7.5)
        pdf.set_text_color(90, 102, 115)
        pdf.cell(w - 5, 4, label)
    pdf.set_y(y + 19)

    pdf.set_font("Helvetica", "", 7.5)
    with pdf.table(col_widths=COL_W, width=CONTENT_W, line_height=4.6, padding=1.4,
                   text_align=("LEFT", "LEFT", "LEFT", "RIGHT", "LEFT", "RIGHT", "LEFT"),
                   borders_layout="HORIZONTAL_LINES", first_row_as_headings=True,
                   headings_style=FontFace(emphasis="BOLD", color=(255, 255, 255), fill_color=NAVY),
                   cell_fill_color=ROW_ALT, cell_fill_mode=TableCellFillMode.ROWS) as table:
        head = table.row()
        for label in ("Part / Product", "Code", "Category", "Stock", "Unit", "Minimum", "Status"):
            head.cell(label)
        for r in report["rows"]:
            row = table.row()
            for value in (r["name"], r["code"], r["category"], r["current_stock"], r["unit"], r["minimum_stock"]):
                row.cell(_t(value))
            color, bg = STATUS_STYLE[r["status"]]
            row.cell(_t(r["status_label"]), style=FontFace(emphasis="BOLD", color=color, fill_color=bg))
    return bytes(pdf.output())
