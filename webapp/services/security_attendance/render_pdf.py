"""PDF renderer (fpdf2, real selectable text, A4 portrait) for report models
built by report_service. Layout follows the William Chiro reference PDF."""
from fpdf import FPDF

NAVY = (22, 50, 79)
GREY = (107, 119, 133)
LABEL_GREY = (90, 102, 115)
CARD_BG = (238, 242, 246)
ROW_ALT = (243, 246, 249)
GREEN_TXT, GREEN_BG = (27, 107, 47), (221, 239, 224)
RED_TXT, RED_BG = (179, 38, 30), (249, 224, 224)
FOOTER_TEXT = "Employee attendance | Extracted from supplied biometric logs"

MARGIN = 11.0
CONTENT_W = 210 - 2 * MARGIN
COLS = (("Date", 27.0), ("Day", 11.0), ("Shift", 13.0), ("Check in", 29.5), ("Check out", 29.5), ("Arrival", 22.0), ("Record note", 56.0))
LINE_H = 3.3
ROW_PAD = 2.1
BOTTOM_LIMIT = 297 - 20


def _t(text):
    """Core PDF fonts are Latin-1; anything else is replaced rather than crashing."""
    return str(text).encode("latin-1", "replace").decode("latin-1")


class _ReportPDF(FPDF):
    def footer(self):
        self.set_y(-12)
        self.set_draw_color(222, 226, 230)
        self.line(MARGIN, self.get_y(), 210 - MARGIN, self.get_y())
        self.set_y(-10)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(*GREY)
        self.set_x(MARGIN)
        self.cell(CONTENT_W - 20, 4, FOOTER_TEXT)
        self.cell(20, 4, f"{self.page_no()}/{{nb}}", align="R")


def _table_header(pdf):
    y = pdf.get_y()
    pdf.set_fill_color(*NAVY)
    pdf.rect(MARGIN, y, CONTENT_W, 6.8, "F")
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.set_text_color(255, 255, 255)
    x = MARGIN
    for label, width in COLS:
        pdf.set_xy(x + 1.6, y)
        pdf.cell(width - 1.6, 6.8, label)
        x += width
    pdf.set_y(y + 6.8)


def _cards(pdf, summary, without_label="Days without records"):
    cards = (
        (summary["days_with_records"], "Days with records", NAVY),
        (summary["days_without_records"], without_label, NAVY),
        (summary["on_time"], "On-time check-ins", GREEN_TXT),
        (summary["late"], "Late check-ins", RED_TXT),
        (summary["total_punches"], "Total punches", NAVY),
    )
    gap = 2.3
    width = (CONTENT_W - gap * 4) / 5
    y = pdf.get_y()
    for i, (value, label, colour) in enumerate(cards):
        x = MARGIN + i * (width + gap)
        pdf.set_fill_color(*CARD_BG)
        pdf.rect(x, y, width, 14, "F", round_corners=True, corner_radius=1.6)
        pdf.set_font("Helvetica", "B", 16)
        pdf.set_text_color(*colour)
        pdf.set_xy(x + 3, y + 1.6)
        pdf.cell(width - 4, 7, str(value))
        pdf.set_font("Helvetica", "", 6.8)
        pdf.set_text_color(*LABEL_GREY)
        pdf.set_xy(x + 3, y + 9.2)
        pdf.cell(width - 4, 3.5, _t(label))
    pdf.set_y(y + 14 + 5)


def _row(pdf, day, index):
    lines = max(1, len(day["check_in"]), len(day["check_out"]))
    note = day["note_text"]
    pdf.set_font("Helvetica", "", 7)
    note_width = COLS[6][1] - 2
    note_lines = pdf.multi_cell(note_width, LINE_H, _t(note), dry_run=True, output="LINES") if note != "-" else [note]
    lines = max(lines, len(note_lines))
    height = lines * LINE_H + ROW_PAD
    if pdf.get_y() + height > BOTTOM_LIMIT:
        return None
    y = pdf.get_y()
    if index % 2 == 1:
        pdf.set_fill_color(*ROW_ALT)
        pdf.rect(MARGIN, y, CONTENT_W, height, "F")
    x = MARGIN
    text_y = y + ROW_PAD / 2
    pdf.set_font("Helvetica", "", 7.5)
    pdf.set_text_color(*NAVY)
    pdf.set_xy(x + 1.6, text_y)
    pdf.cell(COLS[0][1], LINE_H, day["date_label"])
    x += COLS[0][1]
    pdf.set_xy(x + 1.6, text_y)
    pdf.cell(COLS[1][1], LINE_H, day["weekday"])
    x += COLS[1][1]
    pdf.set_xy(x + 1.6, text_y)
    pdf.set_text_color(*(NAVY if day["shift"] else GREY))
    pdf.cell(COLS[2][1], LINE_H, day["shift"] or "-")
    x += COLS[2][1]
    for key, width in (("check_in", COLS[3][1]), ("check_out", COLS[4][1])):
        values = day[key] or ["-"]
        for n, value in enumerate(values):
            pdf.set_xy(x + 1.6, text_y + n * LINE_H)
            pdf.set_text_color(*(NAVY if day[key] else GREY))
            pdf.cell(width, LINE_H, value)
        x += width
    arrival_w = COLS[5][1]
    if day["arrival"]:
        on_time = day["arrival"] == "On time"
        pdf.set_fill_color(*(GREEN_BG if on_time else RED_BG))
        pdf.rect(x, y, arrival_w - 2.5, height, "F")
        pdf.set_font("Helvetica", "B", 7.5)
        pdf.set_text_color(*(GREEN_TXT if on_time else RED_TXT))
        pdf.set_xy(x + 1.6, text_y)
        pdf.cell(arrival_w, LINE_H, day["arrival"])
    else:
        pdf.set_text_color(*GREY)
        pdf.set_xy(x + 1.6, text_y)
        pdf.cell(arrival_w, LINE_H, "-")
    x += arrival_w
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(*(GREY if note == "-" else LABEL_GREY))
    pdf.set_xy(x + 1.6, text_y)
    pdf.multi_cell(note_width, LINE_H, _t(note))
    pdf.set_y(y + height)
    return True


def _report(pdf, report):
    pdf.add_page()
    pdf.set_y(11)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(*LABEL_GREY)
    pdf.cell(CONTENT_W, 4, _t(report["kicker"]))
    pdf.set_y(17)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "B", 22)
    pdf.set_text_color(*NAVY)
    pdf.cell(CONTENT_W, 10, _t(report["employee"]["name"]))
    pdf.set_y(28)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(*GREY)
    pdf.cell(CONTENT_W, 5, _t(report["meta_line"]))
    pdf.set_y(33.5)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "", 7.5)
    pdf.set_text_color(*LABEL_GREY)
    pdf.cell(CONTENT_W, 4, _t(f"Attendance rules   {report['rules']['day_text']}   |   {report['rules']['night_text']}"))
    pdf.set_y(40)
    _cards(pdf, report["summary"], report["labels"]["days_without_records"])
    _table_header(pdf)
    for index, day in enumerate(report["days"]):
        if _row(pdf, day, index) is None:
            pdf.add_page()
            pdf.set_y(11)
            pdf.set_x(MARGIN)
            pdf.set_font("Helvetica", "B", 9)
            pdf.set_text_color(*NAVY)
            pdf.cell(CONTENT_W, 5, _t(f"{report['employee']['name']} (continued)   {report['meta_line'].split('|')[-1].strip()}"))
            pdf.set_y(18)
            _table_header(pdf)
            _row(pdf, day, index)
    if not report["days"]:
        pdf.set_font("Helvetica", "", 8)
        pdf.set_text_color(*GREY)
        pdf.set_x(MARGIN)
        pdf.cell(CONTENT_W, 8, "No attendance data has been imported for this period.")
        pdf.ln(8)
    # "Reading the records" — kept together with the table; moves to a fresh page if needed.
    pdf.set_font("Helvetica", "", 7)
    foot_lines = pdf.multi_cell(CONTENT_W, 3.4, _t(report["footnote"]), dry_run=True, output="LINES")
    if pdf.get_y() + 8 + len(foot_lines) * 3.4 > BOTTOM_LIMIT:
        pdf.add_page()
        pdf.set_y(11)
    pdf.set_y(pdf.get_y() + 5)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_text_color(*NAVY)
    pdf.cell(CONTENT_W, 4.5, "Reading the records")
    pdf.set_y(pdf.get_y() + 5)
    pdf.set_x(MARGIN)
    pdf.set_font("Helvetica", "", 7)
    pdf.set_text_color(*LABEL_GREY)
    pdf.multi_cell(CONTENT_W, 3.4, _t(report["footnote"]))


def render_pdf(reports, compress=True):
    pdf = _ReportPDF(orientation="P", unit="mm", format="A4")
    pdf.set_compression(compress)
    pdf.set_auto_page_break(False)
    pdf.set_margins(MARGIN, 11, MARGIN)
    pdf.alias_nb_pages("{nb}")
    pdf.set_title("Biometric Attendance Report")
    if not reports:
        pdf.add_page()
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 10, "No employees to report.")
    for report in reports:
        _report(pdf, report)
    return bytes(pdf.output())
