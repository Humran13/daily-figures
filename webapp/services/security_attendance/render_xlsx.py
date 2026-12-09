"""Excel renderer (openpyxl). One report -> a single formatted sheet;
several -> a Summary sheet plus one sheet per employee."""
import io
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

HEADER_FILL = PatternFill("solid", fgColor="16324F")
ON_TIME_FILL = PatternFill("solid", fgColor="DDEFE0")
LATE_FILL = PatternFill("solid", fgColor="F9E0E0")
CARD_FILL = PatternFill("solid", fgColor="EEF2F6")
WHITE_BOLD = Font(bold=True, color="FFFFFF")


def _sheet_name(report, used):
    base = re.sub(r"[\[\]:*?/\\]", " ", f"{report['employee']['user_id']} {report['employee']['name']}").strip()[:28] or "Employee"
    name, n = base, 2
    while name.lower() in used:
        name = f"{base[:25]} {n}"
        n += 1
    used.add(name.lower())
    return name


def _employee_sheet(ws, report):
    ws["A1"] = report["kicker"]
    ws["A1"].font = Font(bold=True, size=9, color="5A6673")
    ws["A2"] = report["employee"]["name"]
    ws["A2"].font = Font(bold=True, size=18, color="16324F")
    ws["A3"] = f"User ID: {report['employee']['user_id']}"
    ws["B3"] = report["period"]["title"]
    ws["C3"] = report["period"]["range_label"]
    ws["A4"] = f"Attendance rules: {report['rules']['day_text']}   |   {report['rules']['night_text']}"
    ws["A4"].font = Font(size=9, color="5A6673")
    s = report["summary"]
    labels = (("Days with records", s["days_with_records"]), (report["labels"]["days_without_records"], s["days_without_records"]),
              ("On-time check-ins", s["on_time"]), ("Late check-ins", s["late"]), ("Total punches", s["total_punches"]))
    for i, (label, value) in enumerate(labels, start=1):
        ws.cell(row=5, column=i, value=label).font = Font(size=9, color="5A6673")
        cell = ws.cell(row=6, column=i, value=value)
        cell.font = Font(bold=True, size=16, color="16324F")
        for r in (5, 6):
            ws.cell(row=r, column=i).fill = CARD_FILL
    for i, head in enumerate(("Work date", "Day", "Shift", "Check in", "Check out", "Arrival", "Record note"), start=1):
        c = ws.cell(row=8, column=i, value=head)
        c.fill, c.font = HEADER_FILL, WHITE_BOLD
    row = 9
    for d in report["days"]:
        ws.cell(row=row, column=1, value=d["date_label"])
        ws.cell(row=row, column=2, value=d["weekday"])
        ws.cell(row=row, column=3, value=d["shift"] or "-")
        ws.cell(row=row, column=4, value="\n".join(d["check_in"]) or "-")
        ws.cell(row=row, column=5, value="\n".join(d["check_out"]) or "-")
        arrival = ws.cell(row=row, column=6, value=d["arrival"] or "-")
        if d["arrival"]:
            arrival.fill = ON_TIME_FILL if d["arrival"] == "On time" else LATE_FILL
            arrival.font = Font(bold=True, color="1B6B2F" if d["arrival"] == "On time" else "B3261E")
        ws.cell(row=row, column=7, value=d["note_text"])
        for col in range(1, 8):
            ws.cell(row=row, column=col).alignment = Alignment(vertical="top", wrap_text=True)
        row += 1
    ws.cell(row=row + 1, column=1, value="Reading the records").font = Font(bold=True)
    ws.cell(row=row + 2, column=1, value=report["footnote"]).alignment = Alignment(wrap_text=True, vertical="top")
    ws.merge_cells(start_row=row + 2, start_column=1, end_row=row + 2, end_column=7)
    ws.row_dimensions[row + 2].height = 60
    for col, width in zip("ABCDEFG", (16, 8, 8, 18, 18, 12, 46)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A9"


def render_xlsx(reports, title="Attendance"):
    wb = Workbook()
    used = {"summary"}
    if len(reports) == 1:
        ws = wb.active
        ws.title = _sheet_name(reports[0], set())
        _employee_sheet(ws, reports[0])
    else:
        ws = wb.active
        ws.title = "Summary"
        ws["A1"] = "Biometric attendance summary"
        ws["A1"].font = Font(bold=True, size=14, color="16324F")
        if reports:
            ws["A2"] = (f"{reports[0]['period']['title']}   |   {reports[0]['period']['range_label']}"
                        + (f"   |   Shift: {reports[0]['shift_filter']['label']}" if reports[0]['shift_filter']['value'] != "all" else ""))
        heads = ("User ID", "Employee", "Days with records", (reports[0]["labels"]["days_without_records"] if reports else "Days without records"), "On-time check-ins",
                 "Late check-ins", "Total punches")
        for i, head in enumerate(heads, start=1):
            c = ws.cell(row=4, column=i, value=head)
            c.fill, c.font = HEADER_FILL, WHITE_BOLD
        for r, report in enumerate(reports, start=5):
            s = report["summary"]
            values = (report["employee"]["user_id"], report["employee"]["name"], s["days_with_records"],
                      s["days_without_records"], s["on_time"], s["late"], s["total_punches"])
            for i, v in enumerate(values, start=1):
                ws.cell(row=r, column=i, value=v)
        for i, width in enumerate((9, 30, 18, 20, 18, 15, 14), start=1):
            ws.column_dimensions[get_column_letter(i)].width = width
        ws.freeze_panes = "A5"
        for report in reports:
            _employee_sheet(wb.create_sheet(_sheet_name(report, used)), report)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
