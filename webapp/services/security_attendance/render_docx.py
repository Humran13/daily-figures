"""Word renderer (python-docx, imported lazily so the rest of the app runs
even where the package is missing). Same report hierarchy as the PDF;
each employee starts on a new page."""
import io

NAVY = "16324F"
FOOTER_TEXT = "Employee attendance | Extracted from supplied biometric logs"


def _shade(cell, hex_fill):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    props = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    props.append(shd)


def _run(paragraph, text, size=9, bold=False, color=None):
    from docx.shared import Pt, RGBColor
    run = paragraph.add_run(text)
    run.font.size = Pt(size)
    run.bold = bold
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    return run


def render_docx(reports):
    from docx import Document
    from docx.enum.text import WD_BREAK
    from docx.shared import Mm

    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(14)
    section.top_margin, section.bottom_margin = Mm(12), Mm(14)
    _run(section.footer.paragraphs[0], FOOTER_TEXT, size=7, color="6B7785")
    if not reports:
        doc.add_paragraph("No employees to report.")
    for index, report in enumerate(reports):
        if index:
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        _run(doc.add_paragraph(), report["kicker"], size=8, bold=True, color="5A6673")
        _run(doc.add_paragraph(), report["employee"]["name"], size=22, bold=True, color=NAVY)
        _run(doc.add_paragraph(), report["meta_line"], size=9, color="6B7785")
        _run(doc.add_paragraph(), f"Attendance rules   {report['rules']['day_text']}   |   {report['rules']['night_text']}",
             size=8, color="5A6673")
        s = report["summary"]
        cards = doc.add_table(rows=2, cols=5)
        for i, (value, label, colour) in enumerate((
            (s["days_with_records"], "Days with records", NAVY), (s["days_without_records"], report["labels"]["days_without_records"], NAVY),
            (s["on_time"], "On-time check-ins", "1B6B2F"), (s["late"], "Late check-ins", "B3261E"),
            (s["total_punches"], "Total punches", NAVY),
        )):
            top, bottom = cards.cell(0, i), cards.cell(1, i)
            _shade(top, "EEF2F6")
            _shade(bottom, "EEF2F6")
            _run(top.paragraphs[0], str(value), size=16, bold=True, color=colour)
            _run(bottom.paragraphs[0], label, size=7, color="5A6673")
        doc.add_paragraph()
        table = doc.add_table(rows=1, cols=7)
        table.style = "Table Grid"
        for i, head in enumerate(("Date", "Day", "Shift", "Check in", "Check out", "Arrival", "Record note")):
            cell = table.rows[0].cells[i]
            _shade(cell, NAVY)
            _run(cell.paragraphs[0], head, size=8, bold=True, color="FFFFFF")
        for day in report["days"]:
            cells = table.add_row().cells
            values = (day["date_label"], day["weekday"], day["shift"] or "-", "\n".join(day["check_in"]) or "-",
                      "\n".join(day["check_out"]) or "-", day["arrival"] or "-", day["note_text"])
            for i, value in enumerate(values):
                _run(cells[i].paragraphs[0], value, size=8, bold=(i == 5 and bool(day["arrival"])),
                     color=("1B6B2F" if day["arrival"] == "On time" else "B3261E") if i == 5 and day["arrival"] else None)
            if day["arrival"]:
                _shade(cells[5], "DDEFE0" if day["arrival"] == "On time" else "F9E0E0")
        _run(doc.add_paragraph(), "Reading the records", size=9, bold=True, color=NAVY)
        _run(doc.add_paragraph(), report["footnote"], size=7, color="5A6673")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
