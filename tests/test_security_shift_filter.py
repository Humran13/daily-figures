"""
Security attendance: Shift filter (all/day/night) and row sorting. The engine
(report_service) is authoritative; the screen, overview, PDF, DOCX and XLSX
all read the same filtered reports. All data is synthetic.
"""
import io

import pytest

from tests.test_security_attendance import BASE, _post, make_attlog
from tests.test_security_shift_settings import sec  # noqa: F401  (fixture)
from webapp.services.security_attendance import report_service
from webapp.services.security_attendance.render_pdf import render_pdf

PUNCHES = [
    (20, "2026-10-05 07:45:00", 0), (20, "2026-10-05 17:00:00", 1),      # Day, on time
    (20, "2026-10-12 18:05:00", 0), (20, "2026-10-13 04:58:00", 1),      # Night, on time, crosses midnight
    (20, "2026-10-14 07:45:00", 0), (20, "2026-10-14 15:00:00", 1),      # Day ...
    (20, "2026-10-14 18:40:00", 0), (20, "2026-10-15 04:00:00", 1),      # ... and Night, same work date (late)
    (20, "2026-10-31 18:00:00", 0), (20, "2026-11-01 04:55:00", 1),      # Night straddling the month end
    (21, "2026-10-06 08:30:00", 0), (21, "2026-10-06 16:00:00", 1),      # Day, late
    (21, "2026-10-20 19:00:00", 0), (21, "2026-10-21 05:30:00", 1),      # Night, late
]


@pytest.fixture()
def data(sec):  # noqa: F811
    assert _post(sec, "/import", [("a_attlog.dat", make_attlog(PUNCHES))]).status_code == 201
    return sec


def reports(c, qs="month=2026-10"):
    res = c.get(f"{BASE}/report?{qs}")
    assert res.status_code == 200, res.get_data(as_text=True)
    return {r["employee"]["user_id"]: r for r in res.get_json()["reports"]}


def recs(r):
    return [(d["date"], d["shift"]) for d in r["days"] if d["has_record"]]


def test_all_shifts_is_the_unchanged_default(data):
    plain = reports(data)
    assert reports(data, "month=2026-10&shift=all") == plain
    assert reports(data, "month=2026-10&shift=") == plain
    assert recs(plain["20"]) == [("2026-10-05", "Day"), ("2026-10-12", "Night"), ("2026-10-14", "Day"),
                                 ("2026-10-14", "Night"), ("2026-10-31", "Night")]
    assert plain["20"]["kicker"] == "BIOMETRIC ATTENDANCE REPORT"
    assert plain["20"]["labels"]["days_without_records"] == "Days without records"
    assert "Shift:" not in plain["20"]["meta_line"]
    assert any(not d["has_record"] for d in plain["20"]["days"])


def test_day_only_and_night_only_rows_and_totals(data):
    day, night = reports(data, "month=2026-10&shift=day")["20"], reports(data, "month=2026-10&shift=night")["20"]
    assert recs(day) == [("2026-10-05", "Day"), ("2026-10-14", "Day")]
    assert recs(night) == [("2026-10-12", "Night"), ("2026-10-14", "Night"), ("2026-10-31", "Night")]
    assert all(d["has_record"] for d in day["days"] + night["days"])   # no filler/no-record rows
    for r, n_days in ((day, 2), (night, 3)):
        s = r["summary"]
        assert s["days_with_records"] == n_days == len(r["days"])
        assert s["on_time"] + s["late"] == len(r["days"])
        assert s["total_punches"] == sum(d["punch_count"] for d in r["days"])
    assert (day["summary"]["on_time"], day["summary"]["late"], day["summary"]["total_punches"]) == (2, 0, 4)
    assert (night["summary"]["on_time"], night["summary"]["late"], night["summary"]["total_punches"]) == (2, 1, 6)
    full = reports(data)["20"]["summary"]
    assert day["summary"]["total_punches"] + night["summary"]["total_punches"] == full["total_punches"]
    assert day["summary"]["on_time"] + night["summary"]["on_time"] == full["on_time"]
    assert day["summary"]["late"] + night["summary"]["late"] == full["late"]


def test_days_without_records_is_shift_aware_and_labelled(data):
    full = reports(data)["20"]["summary"]
    night = reports(data, "month=2026-10&shift=night")["20"]
    day = reports(data, "month=2026-10&shift=day")["20"]
    # coverage is the same, so every covered day is either with or without a record of that shift
    covered = full["days_with_records"] + full["days_without_records"] - 0
    assert night["summary"]["days_with_records"] + night["summary"]["days_without_records"] == covered
    assert night["summary"]["days_without_records"] == covered - 3
    assert day["summary"]["days_without_records"] == covered - 2
    assert night["labels"]["days_without_records"] == "Days without Night Shift records"
    assert day["labels"]["days_without_records"] == "Days without Day Shift records"
    assert "Days without Night Shift records" in night["footnote"]


def test_heading_identifies_the_active_filter(data):
    night = reports(data, "month=2026-10&shift=night")["20"]
    assert night["kicker"] == "BIOMETRIC ATTENDANCE REPORT - NIGHT SHIFT"
    assert night["meta_line"].endswith("Shift: Night Shift")
    assert night["shift_filter"] == {"value": "night", "label": "Night Shift"}
    assert "Day Shift: 05:00-17:30" in night["footnote"] and night["rules"]["night_text"]  # rules text kept


def test_cross_midnight_night_stays_in_october_and_month_boundaries(data):
    oct_night = reports(data, "month=2026-10&shift=night")["20"]
    row = [d for d in oct_night["days"] if d["date"] == "2026-10-31"][0]
    assert row["check_in"] == ["18:00:00"] and row["check_out"] == ["01 Nov 04:55:00"] and row["shift"] == "Night"
    nov_night = reports(data, "month=2026-11&shift=night").get("20")
    assert nov_night is None or recs(nov_night) == []   # the 1 Nov checkout is not a November shift
    nov_day = reports(data, "month=2026-11&shift=day").get("20")
    assert nov_day is None or recs(nov_day) == []       # nor a Day shift


def test_employee_and_search_combine_with_shift(data):
    one = reports(data, "month=2026-10&shift=night&user_id=21")
    assert list(one) == ["21"] and recs(one["21"]) == [("2026-10-20", "Night")]
    assert one["21"]["summary"]["late"] == 1
    ov = data.get(f"{BASE}/overview?month=2026-10&shift=day&q=21").get_json()
    assert [r["user_id"] for r in ov["rows"]] == ["21"]
    assert ov["rows"][0]["days_with_records"] == 1 and ov["shift_filter"]["value"] == "day"
    assert ov["rows"][0]["labels"]["days_without_records"] == "Days without Day Shift records"
    assert data.get(f"{BASE}/overview?month=2026-10&shift=night&q=nobody-here").get_json()["rows"] == []


def test_overview_totals_match_the_filtered_reports(data):
    for shift in ("all", "day", "night"):
        rep = reports(data, f"month=2026-10&shift={shift}")
        rows = data.get(f"{BASE}/overview?month=2026-10&shift={shift}").get_json()["rows"]
        for row in rows:
            s = rep[row["user_id"]]["summary"]
            assert {k: row[k] for k in s} == s


@pytest.mark.parametrize("path", ["/report", "/overview", "/report.pdf", "/report.xlsx", "/report.docx"])
@pytest.mark.parametrize("qs", ["shift=evening", "shift=NIGHT;drop", "sort=sideways", "shift=<script>"])
def test_invalid_values_are_rejected_not_guessed(data, path, qs):
    res = data.get(f"{BASE}{path}?month=2026-10&{qs}")
    assert res.status_code == 400 and "error" in res.get_json()


def test_shift_value_is_case_insensitive_but_exact(data):
    assert recs(reports(data, "month=2026-10&shift=Night")["20"]) == recs(reports(data, "month=2026-10&shift=night")["20"])


def test_sorting(data):
    asc = recs(reports(data)["20"])
    assert recs(reports(data, "month=2026-10&sort=date_asc")["20"]) == asc
    assert [d["date"] for d in reports(data, "month=2026-10&sort=date_desc")["20"]["days"] if d["has_record"]] == \
        sorted([d for d, _ in asc], reverse=True)
    dayfirst = recs(reports(data, "month=2026-10&sort=day_first")["20"])
    assert dayfirst == [("2026-10-05", "Day"), ("2026-10-14", "Day"), ("2026-10-12", "Night"),
                        ("2026-10-14", "Night"), ("2026-10-31", "Night")]
    nightfirst = recs(reports(data, "month=2026-10&sort=night_first")["20"])
    assert nightfirst == [("2026-10-12", "Night"), ("2026-10-14", "Night"), ("2026-10-31", "Night"),
                          ("2026-10-05", "Day"), ("2026-10-14", "Day")]
    full = reports(data, "month=2026-10&sort=night_first")["20"]["days"]
    assert all(d["shift"] is None for d in full[5:])        # no-record rows sink to the end
    assert sorted(recs(reports(data, "month=2026-10&sort=night_first")["20"])) == sorted(asc)  # same rows, never reclassified
    assert recs(reports(data, "month=2026-10&shift=night&sort=date_desc")["20"])[0] == ("2026-10-31", "Night")


def test_sort_does_not_change_summary(data):
    base = reports(data)["20"]["summary"]
    for s in ("date_desc", "day_first", "night_first"):
        assert reports(data, f"month=2026-10&sort={s}")["20"]["summary"] == base


def _xlsx_cells(res):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(res.data))
    return [str(c.value) for ws in wb for row in ws.iter_rows() for c in row if c.value is not None]


def test_pdf_xlsx_docx_and_print_data_honour_the_filter(data):
    qs = "month=2026-10&user_id=20&shift=night&sort=night_first"
    (rep,) = reports(data, qs).values()
    pdf = data.get(f"{BASE}/report.pdf?{qs}")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    text = render_pdf([rep], compress=False).decode("latin-1")
    assert "NIGHT SHIFT" in text and "Days without Night Shift records" in text
    assert text.count("(Day)") == 1 and "(Night)" in text   # "Day" once = the weekday column header and "(17:00:00)" not in text
    cells = _xlsx_cells(data.get(f"{BASE}/report.xlsx?{qs}"))
    assert "Night" in cells and cells.count("Day") == 1 and "17:00:00" not in cells and "04:58:00" not in cells
    assert "13 Oct 04:58:00" in cells and "01 Nov 04:55:00" in cells
    assert any("NIGHT SHIFT" in c for c in cells) and "Days without Night Shift records" in cells
    # the Summary sheet and its columns follow the filter too
    allcells = _xlsx_cells(data.get(f"{BASE}/report.xlsx?month=2026-10&shift=day"))
    assert any("Shift: Day Shift" in c for c in allcells) and "Days without Day Shift records" in allcells
    try:
        from docx import Document
    except ImportError:
        return
    doc = Document(io.BytesIO(data.get(f"{BASE}/report.docx?{qs}").data))
    words = " ".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
    assert "NIGHT SHIFT" in words and "Days without Night Shift records" in words
    assert "17:00:00" not in words and "13 Oct 04:58:00" in words
    cellrows = [[c.text for c in r.cells] for t in doc.tables for r in t.rows]
    assert sum(c == "Day" for row in cellrows for c in row) == 1   # only the weekday header


def test_exports_match_screen_totals(data):
    (rep,) = reports(data, "month=2026-10&user_id=20&shift=night").values()
    s = rep["summary"]
    cells = _xlsx_cells(data.get(f"{BASE}/report.xlsx?month=2026-10&user_id=20&shift=night"))
    assert str(s["total_punches"]) in cells and str(s["on_time"]) in cells and str(s["late"]) in cells


def test_authorization_is_unchanged(client):
    for p in ("/overview", "/report", "/report.pdf"):
        assert client.get(f"{BASE}{p}?shift=night").status_code in (401, 403)


def test_engine_rejects_unknown_options_directly():
    with pytest.raises(report_service.ReportOptionError):
        report_service.normalise_shift("morning")
    with pytest.raises(report_service.ReportOptionError):
        report_service.normalise_sort("name")
    assert report_service.normalise_shift(None) == "all" and report_service.normalise_sort("") == "date_asc"
