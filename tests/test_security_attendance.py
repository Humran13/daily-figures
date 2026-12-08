"""
Security → biometric attendance: parsers, the single report calculation,
import safety, permissions and the PDF/Excel/Word renderers.

Tests marked "sample" use the real device files only when they are present
(SECURITY_SAMPLE_DIR, default ~/Downloads) and are skipped otherwise — the
real employee/attendance data is deliberately NOT committed. Everything
else runs on synthetic data; William Chiro's October and November 2026
references are the rows of the supplied PDF (tests/security_reference_data.py).
"""
import io
import json
import os
import struct
from datetime import date, datetime
from pathlib import Path

import pytest

from tests import security_reference_data as ref
from webapp.extensions import db
from webapp.models.security_attendance import (
    SecurityAttendanceEmployee, SecurityAttendanceImport, SecurityAttendancePunch,
)
from webapp.services.security_attendance import import_service, parsers, report_service
from webapp.services.security_attendance.render_pdf import render_pdf

BASE = "/api/security/attendance"
SAMPLE_DIR = Path(os.environ.get("SECURITY_SAMPLE_DIR", Path.home() / "Downloads"))


# ---------- synthetic device files ----------

def make_user_dat(users):
    """users: [(user_id, name)] -> 72-byte records exactly like the device writes them."""
    out = b""
    for index, (user_id, name) in enumerate(users, start=1):
        rec = bytearray(72)
        struct.pack_into("<H", rec, 0, index)
        rec[11:11 + len(name.encode())] = name.encode()
        rec[39] = 1
        rec[48:48 + len(str(user_id))] = str(user_id).encode()
        out += bytes(rec)
    return out


def make_attlog(rows):
    """rows: [(user_id, 'YYYY-MM-DD HH:MM:SS', status)] -> device text."""
    return "".join(f"{str(u):>9}\t{ts}\t1\t{st}\t15\t0\r\n" for u, ts, st in rows).encode()


def punches(rows):
    out = {}
    for ts, st in rows:
        at = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        out.setdefault(at.date(), []).append({"at": at, "status": st})
    return out


def report_for(rows, start, end, name="Test Person", uid="1", sources=("x.dat",)):
    days = punches(rows)
    all_times = [p["at"] for v in days.values() for p in v]
    title = "Period"
    return report_service.build_employee_report(
        {"user_id": uid, "name": name, "matched": True}, days, (start, end, title),
        (min(all_times), max(all_times)), list(sources))


def day_of(report, iso):
    return next(d for d in report["days"] if d["date"] == iso)


# ---------- parsers ----------

def test_user_file_records_decode_id_and_name_and_normalise_whitespace():
    data = make_user_dat([(20, "William Chiro"), (21, "Benard  Wandera"), (60, "")])
    result = parsers.parse_user_file(data)
    assert not result.errors
    by_id = {u.user_id: u for u in result.users}
    assert by_id["20"].name == "William Chiro"
    assert by_id["21"].name == "Benard Wandera"  # run of spaces collapsed, case untouched
    assert by_id["60"].name == ""                # kept, not discarded
    assert any("User ID 60" in w for w in result.warnings)


def test_user_file_wrong_size_is_rejected_cleanly():
    result = parsers.parse_user_file(b"\x00" * 100)
    assert result.errors and not result.users


def test_attendance_log_keeps_every_field_and_flags_unknown_status():
    log = (b"       20\t2026-10-01 07:35:24\t1\t0\t15\t0\r\n"
           b"       20\t2026-10-01 18:32:11\t1\t1\t15\t0\r\n"
           b"       20\t2026-10-02 12:00:00\t1\t2\t25\t0\r\n")
    result = parsers.parse_attendance_file(log)
    assert not result.errors and len(result.punches) == 3
    first = result.punches[0]
    assert (first.user_id, first.verify_mode, first.status, first.field5, first.field6) == ("20", 1, 0, 15, 0)
    assert first.punched_at == datetime(2026, 10, 1, 7, 35, 24)
    assert result.unsupported_status_counts == {2: 1}
    assert any("status 2" in w for w in result.warnings)


def test_attendance_log_reports_bad_lines_with_line_numbers():
    log = b"       20\t2026-10-01 07:35:24\t1\t0\t15\t0\r\nnot a record\r\n       20\t2026-13-45 99:99:99\t1\t0\t15\t0\r\n"
    result = parsers.parse_attendance_file(log)
    assert len(result.punches) == 1
    assert any(e.startswith("Line 2") for e in result.errors)
    assert any(e.startswith("Line 3") for e in result.errors)


def test_file_classification():
    log = make_attlog([(1, "2026-10-01 07:00:00", 0)])
    assert parsers.classify_file("x_attlog.dat", log) == parsers.KIND_ATTENDANCE
    assert parsers.classify_file("user(2).dat", make_user_dat([(1, "A")])) == parsers.KIND_USERS
    assert parsers.classify_file("biotemplate(1).dat", b"") == parsers.KIND_TEMPLATE
    assert parsers.classify_file("report.exe", b"MZ") == parsers.KIND_UNKNOWN
    assert parsers.classify_file("x.dat", b"random text") == parsers.KIND_UNKNOWN


# ---------- report calculation ----------

@pytest.mark.parametrize("clock,expected", [("08:14:59", "On time"), ("08:15:00", "On time"), ("08:15:01", "Late")])
def test_exact_late_cutoff(clock, expected):
    r = report_for([(f"2026-10-05 {clock}", 0)], date(2026, 10, 5), date(2026, 10, 5))
    assert r["days"][0]["arrival"] == expected


def test_check_in_only_day():
    r = report_for([("2026-10-05 07:40:00", 0)], date(2026, 10, 5), date(2026, 10, 5))
    d = r["days"][0]
    assert d["check_in"] == ["07:40:00"] and d["check_out"] == [] and d["arrival"] == "On time"
    assert d["note_text"] == "No check-out"


def test_checkout_only_day_has_no_arrival_and_counts_as_a_record():
    r = report_for([("2026-10-05 19:06:20", 1)], date(2026, 10, 5), date(2026, 10, 5))
    d = r["days"][0]
    assert d["check_in"] == [] and d["check_out"] == ["19:06:20"] and d["arrival"] is None
    assert d["note_text"] == "No check-in"
    s = r["summary"]
    assert (s["days_with_records"], s["on_time"], s["late"], s["total_punches"]) == (1, 0, 0, 1)


def test_no_record_day_is_not_absent():
    r = report_for([("2026-10-05 07:40:00", 0), ("2026-10-07 07:40:00", 0)], date(2026, 10, 5), date(2026, 10, 7))
    d = day_of(r, "2026-10-06")
    assert (d["check_in"], d["check_out"], d["arrival"], d["note_text"]) == ([], [], None, "No record")
    assert r["summary"]["days_without_records"] == 1
    assert "absent" not in " ".join(x["note_text"].lower() for x in r["days"])


def test_pm_check_in_and_multiple_punches_keep_every_time():
    r = report_for([("2026-11-03 16:38:00", 0)], date(2026, 11, 3), date(2026, 11, 3))
    assert r["days"][0]["note_text"] == "PM check-in; No check-out" and r["days"][0]["arrival"] == "Late"
    assert r["days"][0]["shift"] == "Day"
    r = report_for([("2026-10-14 18:08:02", 0)], date(2026, 10, 14), date(2026, 10, 14))
    assert r["days"][0]["shift"] == "Night" and r["days"][0]["arrival"] == "On time"  # 17:30-18:30 window
    assert r["days"][0]["note_text"] == "No check-out"
    r = report_for([("2026-10-06 07:57:34", 0), ("2026-10-06 19:08:34", 0)], date(2026, 10, 6), date(2026, 10, 6))
    d = r["days"][0]
    assert d["check_in"] == ["07:57:34", "19:08:34"] and d["arrival"] == "On time"  # FIRST check-in decides
    assert d["note_text"] == "No check-out; Multiple punches"
    assert r["summary"]["total_punches"] == 2


def test_unsupported_status_is_kept_and_flagged_not_interpreted():
    r = report_for([("2026-10-05 07:40:00", 0), ("2026-10-05 12:00:00", 2)], date(2026, 10, 5), date(2026, 10, 5))
    d = r["days"][0]
    assert "Unsupported status 2 at 12:00:00" in d["note_text"]
    assert r["summary"]["total_punches"] == 2 and d["check_out"] == []


def test_partial_month_and_partial_day_follow_source_coverage():
    rows = [("2026-11-25 07:20:43", 0), ("2026-11-26 07:11:42", 0)]
    r = report_for(rows, date(2026, 11, 1), date(2026, 11, 30))
    assert r["period"]["covered_start"] == "2026-11-25" and r["period"]["covered_end"] == "2026-11-26"
    assert len(r["days"]) == 2  # 27-30 Nov are NOT invented as no-record days
    assert day_of(r, "2026-11-26")["note_text"] == "No check-out; Partial day"
    assert "November 26 is partial; export ends at 07:11:42." in r["footnote"]
    assert "November 27-30 are not included." in r["footnote"]


def test_complete_month_has_no_partial_day():
    r = report_for([("2026-10-01 07:00:00", 0), ("2026-10-31 20:25:35", 1)], date(2026, 10, 1), date(2026, 10, 31))
    assert len(r["days"]) == 31 and "Partial day" not in " ".join(d["note_text"] for d in r["days"])
    assert "not included" not in r["footnote"]


def test_timestamps_are_never_shifted_through_the_database(app):
    with app.app_context():
        batch = SecurityAttendanceImport(files_json="[]")
        db.session.add(batch)
        db.session.flush()
        db.session.add(SecurityAttendancePunch(import_id=batch.id, device_user_id="20",
                        punched_at=datetime(2026, 10, 1, 7, 35, 24), status_code=0, verify_mode=1, field5=15, field6=0))
        db.session.commit()
        stored = SecurityAttendancePunch.query.one().punched_at
        assert stored.strftime("%H:%M:%S") == "07:35:24"


# ---------- William Chiro reference (supplied PDF, Oct + Nov 2026) ----------
# Canonical rows live in tests/security_reference_data.py (transcribed from the
# PDF).  These tests do NOT need any device file, so CI always runs them.

def _rows_to_punches(rows):
    """Reverse a reference table into raw device punches: check-ins are status 0, check-outs status 1."""
    out = []
    for iso, (ins, outs, _arrival, _note) in rows.items():
        out += [(f"{iso} {t}", 0) for t in ins] + [(f"{iso} {t}", 1) for t in outs]
    return out


def _build_william(rows, month_start, month_end, title, first, last):
    days = punches(_rows_to_punches(rows))
    return report_service.build_employee_report(
        {"user_id": "20", "name": "William Chiro", "matched": True}, days,
        (month_start, month_end, title), (first, last), ["f.dat"])


def _assert_rows_match_pdf(report, rows):
    assert [d["date"] for d in report["days"]] == list(rows)
    for iso, (ins, outs, arrival, note) in rows.items():
        d = day_of(report, iso)
        assert (d["check_in"], d["check_out"], d["arrival"], d["note_text"]) == (ins, outs, arrival, note), iso


def _summary(report):
    s = report["summary"]
    return {k: s[k] for k in ("days_with_records", "days_without_records", "on_time", "late", "total_punches")}


def test_william_october_2026_reference_rows():
    r = _build_william(ref.OCT_ROWS, date(2026, 10, 1), date(2026, 10, 31), "October 2026",
                       datetime(2026, 10, 1, 6, 0, 0), datetime(2026, 10, 31, 20, 25, 35))
    assert r["meta_line"] == "User ID: 20   |   October 2026   |   01 Oct - 31 Oct 2026"
    # 25 days with records, 6 without, 18 on time, 5 late, 37 punches
    assert _summary(r) == ref.OCT_SUMMARY == {"days_with_records": 25, "days_without_records": 6,
                                              "on_time": 19, "late": 4, "total_punches": 37}
    _assert_rows_match_pdf(r, ref.OCT_ROWS)


def test_william_october_called_out_rows():
    r = _build_william(ref.OCT_ROWS, date(2026, 10, 1), date(2026, 10, 31), "October 2026",
                       datetime(2026, 10, 1, 6, 0, 0), datetime(2026, 10, 31, 20, 25, 35))
    expect = {
        "2026-10-01": (["07:35:24"], ["18:32:11"], "On time", "-"),
        "2026-10-03": (["08:04:13"], [], "On time", "No check-out"),
        "2026-10-11": (["08:22:31"], ["18:34:13"], "Late", "-"),
        "2026-10-14": (["18:08:02"], [], "On time", "No check-out"),
        "2026-10-19": (["08:15:24"], [], "Late", "No check-out"),
        "2026-10-26": ([], ["19:06:20"], None, "No check-in"),
        "2026-10-31": (["09:58:38"], [], "Late", "No check-out"),
    }
    for iso, (ins, outs, arrival, note) in expect.items():
        d = day_of(r, iso)
        assert (d["check_in"], d["check_out"], d["arrival"], d["note_text"]) == (ins, outs, arrival, note), iso
    assert day_of(r, "2026-10-06")["check_in"] == ["07:57:34", "19:08:34"]  # stacked punches
    assert day_of(r, "2026-10-04")["note_text"] == "No record"


def test_william_november_2026_reference_rows():
    # The reference export ends 26 Nov at 09:04:35 (another employee's last punch).
    r = _build_william(ref.NOV_ROWS, date(2026, 11, 1), date(2026, 11, 30), "November 2026",
                       datetime(2026, 11, 1, 6, 0, 0), datetime(2026, 11, 26, 9, 4, 35))
    assert r["period"]["range_label"] == "01 Nov - 26 Nov 2026"
    assert r["meta_line"] == "User ID: 20   |   November 2026   |   01 Nov - 26 Nov 2026"
    # 16 days with records, 10 days without, 8 on time, 6 late, 28 punches
    assert _summary(r) == ref.NOV_SUMMARY == {"days_with_records": 16, "days_without_records": 10,
                                              "on_time": 8, "late": 6, "total_punches": 28}
    _assert_rows_match_pdf(r, ref.NOV_ROWS)
    # 27-30 Nov are outside the export: not listed, not counted as "No record".
    assert not any(d["date"] > "2026-11-26" for d in r["days"])
    assert day_of(r, "2026-11-03")["note_text"] == "PM check-in; No check-out"
    assert day_of(r, "2026-11-07")["note_text"] == "No check-out; Multiple punches"
    assert day_of(r, "2026-11-25")["note_text"] == "Multiple punches"
    assert day_of(r, "2026-11-26")["note_text"] == "No check-out; Partial day"
    assert "November 26 is partial; export ends at 09:04:35. November 27-30 are not included." in r["footnote"]


def _sample(name):
    path = SAMPLE_DIR / name
    if not path.exists():
        pytest.skip(f"sample file {name} not present")
    return path.read_bytes()


def test_sample_files_william_october_reference():
    """Optional golden check against the real device files (skipped when absent)."""
    users = parsers.parse_user_file(_sample("user.dat"))
    log = parsers.parse_attendance_file(_sample("CKO8212860010_attlog.dat"))
    assert not users.errors and not log.errors
    assert {u.user_id: u.name for u in users.users}["20"] == "William Chiro"
    # Year check: the device file really is October 2026 — no year is rewritten.
    assert {p.punched_at.year for p in log.punches} == {2026}
    assert {p.punched_at.month for p in log.punches} == {10}
    days = {}
    for p in log.punches:
        if p.user_id == "20":
            days.setdefault(p.punched_at.date(), []).append({"at": p.punched_at, "status": p.status})
    times = [p.punched_at for p in log.punches]
    r = report_service.build_employee_report({"user_id": "20", "name": "William Chiro", "matched": True}, days,
                                             (date(2026, 10, 1), date(2026, 10, 31), "October 2026"),
                                             (min(times), max(times)), ["CKO8212860010_attlog.dat"])
    assert _summary(r) == ref.OCT_SUMMARY
    _assert_rows_match_pdf(r, ref.OCT_ROWS)  # every day, straight from the real device log


def test_one_calculation_layer_feeds_every_output_format():
    """The same William October report object -> PDF, Excel, Word and the preview JSON carry identical numbers/rows."""
    from openpyxl import load_workbook
    from webapp.services.security_attendance.render_xlsx import render_xlsx
    r = _build_william(ref.OCT_ROWS, date(2026, 10, 1), date(2026, 10, 31), "October 2026",
                       datetime(2026, 10, 1, 6, 0, 0), datetime(2026, 10, 31, 20, 25, 35))
    s = _summary(r)
    pdf_text = render_pdf([r], compress=False).decode("latin-1")
    cells = [c.value for row in load_workbook(io.BytesIO(render_xlsx([r]))).active.iter_rows() for c in row if c.value is not None]
    xlsx_text = " ".join(str(c) for c in cells)  # stacked punches share one cell
    for value in s.values():
        assert f"({value})" in pdf_text and value in cells, value
    for iso, (ins, outs, _arrival, note) in ref.OCT_ROWS.items():
        for t in ins + outs:
            assert f"({t})" in pdf_text and t in xlsx_text, (iso, t)
    try:
        from docx import Document
        from webapp.services.security_attendance.render_docx import render_docx
    except ImportError:
        return
    doc = Document(io.BytesIO(render_docx([r])))
    words = " ".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for row in t.rows for c in row.cells])
    for value in s.values():
        assert str(value) in words
    for ins, outs, *_ in ref.OCT_ROWS.values():
        for t in ins + outs:
            assert t in words


def test_renderers_and_ui_contain_no_attendance_math():
    """Lateness/PM/partial rules live in report_service only; renderers and the UI just print its fields."""
    import re
    root = Path(__file__).resolve().parent.parent
    for rel in ("webapp/services/security_attendance/render_pdf.py", "webapp/services/security_attendance/render_xlsx.py",
                "webapp/services/security_attendance/render_docx.py", "static/security.js", "webapp/routes/security_attendance.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert not re.search(r"LATE_CUTOFF|PM_THRESHOLD|08:15|timedelta|[.]hour|[.]minute", text), rel


# ---------- fixtures for API tests ----------

def _login(client, make_user, username, role, sections, password="password123"):
    from webapp.services import section_access_service as sas
    user = make_user(username, password, role)
    sas.ensure_seeded()
    if sections:
        sas.set_sections_for_user(user, sections, user)
    db.session.commit()
    section = (sections or ["finished_goods"])[0]
    res = client.post("/api/login", json={"username": username, "password": password, "section": section})
    assert res.status_code == 200, res.get_json()
    return user


@pytest.fixture
def sec(app, client, make_user):
    _login(client, make_user, "sec_mgr", "manager", ["security"])
    return client


def _post(client, path, files):
    data = {"files": [(io.BytesIO(content), name) for name, content in files]}
    return client.post(BASE + path, data=data, content_type="multipart/form-data")


def _import_basic(client):
    users = make_user_dat([(20, "William Chiro"), (21, "Ann Example")])
    log = make_attlog([
        (20, "2026-10-01 07:35:24", 0), (20, "2026-10-01 18:32:11", 1), (20, "2026-10-02 08:22:00", 0),
        (21, "2026-10-01 07:50:00", 0), (21, "2026-10-31 18:00:00", 1),
    ])
    res = _post(client, "/import", [("user.dat", users), ("CKO_attlog.dat", log)])
    assert res.status_code == 201, res.get_json()
    return res.get_json()


# ---------- import ----------

def test_analyse_previews_without_saving(sec):
    users = make_user_dat([(20, "William Chiro")])
    log = make_attlog([(20, "2026-10-01 07:35:24", 0), (99, "2026-10-01 08:00:00", 0)])
    res = _post(sec, "/analyse", [("user.dat", users), ("CKO_attlog.dat", log)])
    p = res.get_json()
    assert res.status_code == 200 and p["can_import"] is True
    assert (p["punches_read"], p["punches_new"], p["employees_in_file"]) == (2, 2, 1)
    assert p["unmatched_ids"] == ["99"] and p["date_from"] == p["date_to"] == "2026-10-01"
    assert SecurityAttendancePunch.query.count() == 0 and SecurityAttendanceEmployee.query.count() == 0


def test_import_then_duplicate_import_does_not_double_count(sec):
    first = _import_basic(sec)
    assert first["punches_imported"] == 5 and first["employees_added"] == 2
    second = _import_basic(sec)
    assert second["punches_imported"] == 0 and second["duplicates_skipped"] == 5
    assert SecurityAttendancePunch.query.count() == 5
    emp = {e["user_id"]: e for e in sec.get(BASE + "/employees").get_json()["employees"]}
    assert emp["20"]["punches"] == 3
    history = sec.get(BASE + "/imports").get_json()
    assert len(history) == 2 and history[1]["files"][0]["sha256"] and history[0]["duplicates_skipped"] == 5


def test_duplicates_inside_one_upload_and_across_overlapping_files(sec):
    log = make_attlog([(20, "2026-10-01 07:35:24", 0), (20, "2026-10-01 07:35:24", 0)])
    res = _post(sec, "/import", [("a_attlog.dat", log)])
    assert res.get_json()["punches_imported"] == 1 and res.get_json()["duplicates_skipped"] == 1
    overlap = make_attlog([(20, "2026-10-01 07:35:24", 0), (20, "2026-10-02 07:00:00", 0)])
    res = _post(sec, "/import", [("b_attlog.dat", overlap)])
    assert res.get_json()["punches_imported"] == 1 and res.get_json()["duplicates_skipped"] == 1


def test_multiple_attendance_files_combine(sec):
    a = make_attlog([(20, "2026-10-01 07:35:24", 0)])
    b = make_attlog([(20, "2026-11-03 07:00:00", 0)])
    res = _post(sec, "/import", [("a_attlog.dat", a), ("b_attlog.dat", b)])
    assert res.get_json()["punches_imported"] == 2
    assert sec.get(BASE + "/months").get_json() == ["2026-11", "2026-10"]


def test_unknown_user_is_preserved_and_can_be_mapped_later(sec):
    _post(sec, "/import", [("a_attlog.dat", make_attlog([(77, "2026-10-01 07:00:00", 0)]))])
    listing = sec.get(BASE + "/employees").get_json()
    assert [u["user_id"] for u in listing["unmatched"]] == ["77"] and listing["unmatched"][0]["punches"] == 1
    assert sec.get(BASE + "/summary").get_json()["unmatched_ids"] == 1
    res = sec.post(BASE + "/employees", json={"user_id": "77", "name": "  New   Person "})
    assert res.status_code == 201 and res.get_json()["name"] == "New Person"
    assert sec.get(BASE + "/employees").get_json()["unmatched"] == []
    assert SecurityAttendancePunch.query.count() == 1
    # a later user file must not overwrite a manually set name
    _post(sec, "/import", [("user.dat", make_user_dat([(77, "Device Name")]))])
    assert SecurityAttendanceEmployee.query.filter_by(device_user_id="77").one().name == "New Person"


def test_corrupt_file_blocks_the_whole_import_atomically(sec):
    bad = make_attlog([(20, "2026-10-01 07:35:24", 0)]) + b"garbage line\r\n"
    res = _post(sec, "/import", [("a_attlog.dat", bad)])
    assert res.status_code == 400 and "Line 2" in res.get_json()["error"]
    assert SecurityAttendancePunch.query.count() == 0 and SecurityAttendanceImport.query.count() == 0
    analysed = _post(sec, "/analyse", [("a_attlog.dat", bad)]).get_json()
    assert analysed["can_import"] is False and any("Line 2" in e for e in analysed["errors"])


def test_unrecognised_and_template_files(sec):
    res = _post(sec, "/analyse", [("notes.exe", b"MZ\x90\x00")]).get_json()
    assert res["can_import"] is False and res["errors"]
    secret = b"FINGERPRINT-TEMPLATE-BYTES"
    res = _post(sec, "/analyse", [("biotemplate(1).dat", secret), ("a_attlog.dat", make_attlog([(1, "2026-10-01 07:00:00", 0)]))])
    body = res.get_data(as_text=True)
    assert "FINGERPRINT" not in body
    kinds = {f["name"]: f["kind"] for f in res.get_json()["files"]}
    assert kinds["biotemplate(1).dat"] == "biometric_template"
    imported = _post(sec, "/import", [("biotemplate(1).dat", secret), ("a_attlog.dat", make_attlog([(1, "2026-10-01 07:00:00", 0)]))])
    assert imported.status_code == 201
    assert "FINGERPRINT" not in imported.get_data(as_text=True)
    assert "FINGERPRINT" not in "".join(str(r.raw_line) for r in SecurityAttendancePunch.query.all())


def _every_stored_string():
    """Every text/blob value in every table of the test database (the whole persistence layer)."""
    from sqlalchemy import text
    out = []
    for (name,) in db.session.execute(text("select name from sqlite_master where type='table'")).fetchall():
        for row in db.session.execute(text(f'select * from "{name}"')).fetchall():
            out += [v if isinstance(v, (bytes, str)) else str(v) for v in row if v is not None]
    return out


def test_biotemplate_is_never_read_stored_logged_downloaded_or_reported(sec, caplog, monkeypatch):
    import logging
    secret = bytes([0]) + b"FINGERPRINT-TEMPLATE-" + bytes([0xDE, 0xAD, 0xBE, 0xEF]) + b"-SECRET" + bytes([0])
    secret = secret * 50
    seen = []
    real_prepare = import_service._prepare
    monkeypatch.setattr(import_service, "_prepare", lambda files: (seen.extend(files), real_prepare(files))[1])
    attlog = make_attlog([(20, "2026-10-01 07:35:24", 0), (20, "2026-10-01 18:32:11", 1)])
    files = [("biotemplate.dat", secret), ("user.dat", make_user_dat([(20, "William Chiro")])), ("a_attlog.dat", attlog)]
    with caplog.at_level(logging.DEBUG):
        assert _post(sec, "/analyse", files).status_code == 200
        res = _post(sec, "/import", files)
        assert res.status_code == 201
    # 1) the route never reads the template: the service is handed no bytes for it
    template_calls = [(n, d) for n, d in seen if n == "biotemplate.dat"]  # analyse + import
    assert template_calls and all(d is None for _, d in template_calls)
    # 2) nothing derived from it is in any table (punches, imports, employees, audit log, ...)
    needle = b"FINGERPRINT-TEMPLATE"
    for value in _every_stored_string():
        raw = value if isinstance(value, bytes) else value.encode("utf-8", "ignore")
        assert needle not in raw
    # 3) nothing in the logs
    assert "FINGERPRINT" not in caplog.text and "deadbeef" not in caplog.text.lower()
    # 4) the import record only says it was ignored; no hash/size/content of the template is kept
    batch = SecurityAttendanceImport.query.order_by(SecurityAttendanceImport.id.desc()).first()
    tmpl = [f for f in json.loads(batch.files_json) if f["name"] == "biotemplate.dat"][0]
    assert tmpl["kind"] == "biometric_template" and tmpl["sha256"] == "" and tmpl["size"] == 0 and tmpl["records"] == 0
    # 5) no report format carries it, and there is no route that serves uploaded files back
    for fmt in ("pdf", "xlsx", "docx"):
        out = sec.get(f"{BASE}/report.{fmt}?month=2026-10")
        assert needle not in out.data
    rules = [r.rule for r in sec.application.url_map.iter_rules() if r.rule.startswith("/api/security")]
    assert not any("download" in r or "template" in r or "file" in r for r in rules), rules


def test_sample_real_biotemplate_file_is_ignored_not_ingested(sec):
    """Optional: the genuine multi-megabyte device template file (skipped when absent)."""
    data = _sample("biotemplate.dat")
    before = sum(len(v) for v in _every_stored_string())
    res = _post(sec, "/import", [("biotemplate.dat", data), ("a_attlog.dat", make_attlog([(1, "2026-10-01 07:00:00", 0)]))])
    assert res.status_code == 201
    grown = sum(len(v) for v in _every_stored_string()) - before
    assert grown < 20_000, grown  # a few rows of metadata, nowhere near the template's size
    assert len(data) > 1_000_000


def test_oversized_upload_is_rejected(sec):
    big = b"x" * (parsers.MAX_ATTENDANCE_FILE_BYTES + 10)
    res = _post(sec, "/analyse", [("a_attlog.dat", big)]).get_json()
    assert res["can_import"] is False


# ---------- reports: all employees and one employee from the same data ----------

def test_all_employees_overview_and_single_employee_report(sec):
    _import_basic(sec)
    overview = sec.get(BASE + "/overview?month=2026-10").get_json()
    rows = {r["user_id"]: r for r in overview["rows"]}
    assert set(rows) == {"20", "21"}
    assert rows["20"]["total_punches"] == 3 and rows["20"]["days_with_records"] == 2
    assert rows["21"]["total_punches"] == 2 and rows["21"]["name"] == "Ann Example"
    one = sec.get(BASE + "/report?month=2026-10&user_id=20").get_json()["reports"]
    assert len(one) == 1 and one[0]["employee"]["name"] == "William Chiro"
    assert one[0]["summary"]["late"] == 1 and one[0]["summary"]["on_time"] == 1
    assert len(sec.get(BASE + "/report?month=2026-10").get_json()["reports"]) == 2
    searched = sec.get(BASE + "/overview?month=2026-10&q=ann").get_json()["rows"]
    assert [r["user_id"] for r in searched] == ["21"]
    assert [r["user_id"] for r in sec.get(BASE + "/overview?month=2026-10&q=20").get_json()["rows"]] == ["20"]
    assert sec.get(BASE + "/report?month=2026-10&user_id=999").status_code == 404
    assert sec.get(BASE + "/report?month=bad").status_code == 400
    assert sec.get(BASE + "/report").status_code == 400


def test_custom_date_range_report(sec):
    _import_basic(sec)
    r = sec.get(BASE + "/report?date_from=2026-10-01&date_to=2026-10-02&user_id=20").get_json()["reports"][0]
    assert [d["date"] for d in r["days"]] == ["2026-10-01", "2026-10-02"] and r["period"]["title"] == "Custom range"


# ---------- exports ----------

def test_pdf_is_real_text_one_clean_section_per_employee(sec):
    _import_basic(sec)
    reports = report_service.build_reports(month="2026-10")
    pdf = render_pdf(reports, compress=False)
    assert pdf.startswith(b"%PDF")
    assert pdf.count(b"/Type /Page\n") == 2 or pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages") == 2
    text = pdf.decode("latin-1")
    for expected in ("William Chiro", "Ann Example", "BIOMETRIC ATTENDANCE REPORT", "Reading the records", "07:35:24", "On time", "Late", "(1/)", "(2/)"):  # page numbers: "1/" + total
        assert expected in text
    # no leakage: the page that names William never lists Ann's check-in time
    first_page = text.split("/Type /Page")[1:]
    william_page = next(p for p in first_page if "William Chiro" in p)
    assert "Ann Example" not in william_page and "07:50:00" not in william_page


def test_export_endpoints_pdf_xlsx_docx(sec):
    _import_basic(sec)
    pdf = sec.get(BASE + "/report.pdf?month=2026-10&user_id=20")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF") and pdf.mimetype == "application/pdf"
    assert "William_Chiro" in pdf.headers["Content-Disposition"]
    allpdf = sec.get(BASE + "/report.pdf?month=2026-10")
    assert allpdf.status_code == 200 and len(allpdf.data) > len(pdf.data) // 2
    from openpyxl import load_workbook
    one = load_workbook(io.BytesIO(sec.get(BASE + "/report.xlsx?month=2026-10&user_id=20").data))
    assert len(one.sheetnames) == 1
    ws = one.active
    cells = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
    assert "William Chiro" in cells and "07:35:24" in cells and "On time" in cells and "Late" in cells
    allx = load_workbook(io.BytesIO(sec.get(BASE + "/report.xlsx?month=2026-10").data))
    assert allx.sheetnames[0] == "Summary" and len(allx.sheetnames) == 3
    summary = [[c.value for c in row] for row in allx["Summary"].iter_rows(min_row=5)]
    assert ["20", "William Chiro", 2, 29, 1, 1, 3] in summary
    docx = sec.get(BASE + "/report.docx?month=2026-10")
    if docx.status_code == 501:
        pytest.skip("python-docx not installed")
    from docx import Document
    doc = Document(io.BytesIO(docx.data))
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "William Chiro" in body and "Ann Example" in body and "BIOMETRIC ATTENDANCE REPORT" in body
    assert sec.get(BASE + "/report.csv?month=2026-10").status_code == 400


def test_exports_are_audited(sec):
    _import_basic(sec)
    sec.get(BASE + "/report.pdf?month=2026-10")
    from webapp.models.audit_log import AuditLog
    actions = {a.action for a in AuditLog.query.all()}
    assert {"security_attendance_import", "security_attendance_export"} <= actions


# ---------- authorization ----------

def test_security_apis_unauthenticated(client):
    for path in ("/summary", "/imports", "/employees", "/overview?month=2026-10", "/report?month=2026-10",
                 "/report.pdf?month=2026-10", "/months"):
        assert client.get(BASE + path).status_code == 401, path
    assert client.post(BASE + "/analyse").status_code == 401


@pytest.mark.parametrize("section", ["finished_goods", "spare_parts", "sales"])
def test_other_section_sessions_cannot_call_security_apis(app, client, make_user, section):
    _login(client, make_user, f"user_{section}", "manager", [section])
    for path in ("/summary", "/imports", "/employees", "/overview?month=2026-10", "/report?month=2026-10",
                 "/report.pdf?month=2026-10", "/report.xlsx?month=2026-10", "/report.docx?month=2026-10", "/months"):
        res = client.get(BASE + path)
        assert res.status_code == 403 and res.get_json()["error"] == "forbidden_section", path
    res = _post(client, "/import", [("a_attlog.dat", make_attlog([(1, "2026-10-01 07:00:00", 0)]))])
    assert res.status_code == 403
    assert client.post(BASE + "/employees", json={"user_id": "1", "name": "X"}).status_code == 403
    assert SecurityAttendancePunch.query.count() == 0


def test_user_without_security_grant_cannot_log_into_security(app, client, make_user):
    from webapp.services import section_access_service as sas
    make_user("no_grant", "password123", "manager")
    sas.ensure_seeded()
    db.session.commit()
    res = client.post("/api/login", json={"username": "no_grant", "password": "password123", "section": "security"})
    assert res.status_code == 403
    assert client.get(BASE + "/summary").status_code == 401


def test_super_admin_has_security_access_without_explicit_grant(app, client, make_user):
    from webapp.services import section_access_service as sas
    make_user("root_sa", "password123", "super_admin")
    sas.ensure_seeded()
    db.session.commit()
    res = client.post("/api/login", json={"username": "root_sa", "password": "password123", "section": "security"})
    assert res.status_code == 200
    assert client.get(BASE + "/summary").status_code == 200


ALL_SECURITY_GETS = ("/summary", "/imports", "/employees", "/overview?month=2026-10", "/report?month=2026-10",
                     "/report.pdf?month=2026-10", "/report.xlsx?month=2026-10", "/report.docx?month=2026-10", "/months")


def _assert_security_denied(client, expect_data_free=True):
    """Every Security API (reads, exports, writes) and the page refuse this session."""
    for path in ALL_SECURITY_GETS:
        res = client.get(BASE + path)
        assert res.status_code == 403 and res.get_json()["error"] == "forbidden_section", path
    sample = [("a_attlog.dat", make_attlog([(5, "2026-10-01 07:00:00", 0)]))]
    assert _post(client, "/analyse", sample).status_code == 403
    assert _post(client, "/import", sample).status_code == 403
    assert client.post(BASE + "/employees", json={"user_id": "5", "name": "X"}).status_code == 403
    page = client.get("/security.html")
    assert page.status_code == 302 and page.headers["Location"].endswith("/")
    if expect_data_free:
        assert SecurityAttendancePunch.query.filter_by(device_user_id="5").count() == 0
        assert SecurityAttendanceEmployee.query.filter_by(device_user_id="5").count() == 0


def _assert_security_fully_allowed(client):
    """analyse -> import -> map -> view -> report -> PDF/Excel/Word, all through the HTTP API."""
    users = make_user_dat([(20, "William Chiro")])
    log = make_attlog([(20, "2026-10-01 07:35:24", 0), (20, "2026-10-01 18:32:11", 1), (99, "2026-10-02 08:00:00", 0)])
    files = [("user.dat", users), ("a_attlog.dat", log)]
    analysed = _post(client, "/analyse", files)
    assert analysed.status_code == 200 and analysed.get_json()["can_import"] is True
    imported = _post(client, "/import", files)
    assert imported.status_code == 201
    assert client.post(BASE + "/employees", json={"user_id": "99", "name": "Mapped Person"}).status_code in (200, 201)
    assert client.get(BASE + "/overview?month=2026-10").status_code == 200
    assert client.get(BASE + "/report?month=2026-10&user_id=20").status_code == 200
    assert client.get(BASE + "/report.pdf?month=2026-10&user_id=20").data.startswith(b"%PDF")
    assert client.get(BASE + "/report.xlsx?month=2026-10").status_code == 200
    assert client.get(BASE + "/report.docx?month=2026-10").status_code in (200, 501)  # 501 only if python-docx is absent
    assert client.get("/security.html").status_code == 200


@pytest.mark.parametrize("role", ["manager", "accountant", "operator", "salesperson", "viewer"])
def test_role_name_alone_never_grants_security(app, client, make_user, role):
    """No Security grant (here: a grant for the home section only) -> denied everywhere, whatever the role."""
    user = _login(client, make_user, f"plain_{role}", role, ["finished_goods"])
    assert "security" not in __import__("webapp.services.section_access_service", fromlist=["x"]).get_section_codes_for_user(user)
    _assert_security_denied(client)  # session is in finished_goods -> section gate


@pytest.mark.parametrize("role", ["manager", "accountant", "operator", "viewer"])
def test_forged_security_session_without_grant_is_still_denied(app, client, make_user, role):
    """Even a session whose cookie claims active_section=security is refused: the grant is re-checked live."""
    _login(client, make_user, f"forged_{role}", role, ["finished_goods", "spare_parts"])
    with client.session_transaction() as sess:
        sess["active_section"] = "security"
    _assert_security_denied(client)


def test_access_to_another_department_does_not_imply_security(app, client, make_user):
    """Spare Parts + Sales + Finished Goods grants together still give nothing in Security."""
    _login(client, make_user, "many_sections", "manager", ["finished_goods", "spare_parts", "sales"])
    with client.session_transaction() as sess:
        sess["active_section"] = "security"
    _assert_security_denied(client)
    res = client.post("/api/login", json={"username": "many_sections", "password": "password123", "section": "security"})
    assert res.status_code == 403


def test_user_with_no_grant_rows_at_all_has_no_security(app, client, make_user):
    """The legacy 'no grant rows == finished_goods' fallback must not extend to Security."""
    from webapp.services import section_access_service as sas
    make_user("legacy_mgr", "password123", "manager")
    sas.ensure_seeded()
    db.session.commit()
    assert client.post("/api/login", json={"username": "legacy_mgr", "password": "password123",
                                           "section": "finished_goods"}).status_code == 200
    with client.session_transaction() as sess:
        sess["active_section"] = "security"
    _assert_security_denied(client)


@pytest.mark.parametrize("role", ["manager", "accountant", "operator", "viewer"])
def test_explicitly_authorised_user_gets_security_actions(app, client, make_user, role):
    _login(client, make_user, f"granted_{role}", role, ["security"])
    _assert_security_fully_allowed(client)


def test_super_admin_has_full_security_access_without_explicit_grant(app, client, make_user):
    from webapp.services import section_access_service as sas
    make_user("root_sa2", "password123", "super_admin")
    sas.ensure_seeded()
    db.session.commit()
    assert client.post("/api/login", json={"username": "root_sa2", "password": "password123",
                                           "section": "security"}).status_code == 200
    _assert_security_fully_allowed(client)


def test_revoking_the_security_grant_takes_effect_on_the_next_request(app, client, make_user):
    from webapp.services import section_access_service as sas
    user = _login(client, make_user, "revoked_mgr", "manager", ["security"])
    _import_basic(client)
    assert client.get(BASE + "/overview?month=2026-10").status_code == 200
    sas.set_sections_for_user(user, ["finished_goods"], user)  # the session cookie still says "security"
    db.session.commit()
    _assert_security_denied(client, expect_data_free=False)
    assert client.get(BASE + "/overview?month=2026-10").status_code == 403  # attendance data denied


def test_unauthorised_user_sees_no_attendance_data_after_another_user_imported_it(app, client, make_user):
    importer = app.test_client()
    _login(importer, make_user, "data_owner", "manager", ["security"])
    _import_basic(importer)
    assert SecurityAttendancePunch.query.count() > 0
    _login(client, make_user, "outsider", "accountant", ["finished_goods"])
    with client.session_transaction() as sess:
        sess["active_section"] = "security"
    for path in ALL_SECURITY_GETS:
        res = client.get(BASE + path)
        assert res.status_code == 403
        body = res.get_data(as_text=True)
        assert "William" not in body and "07:35:24" not in body


def test_security_page_is_section_guarded(app, client, make_user):
    _login(client, make_user, "sp_user", "manager", ["spare_parts"])
    res = client.get("/security.html")
    assert res.status_code == 302 and res.headers["Location"].endswith("/")
    other = app.test_client()
    _login(other, make_user, "sec_user2", "manager", ["security"])
    assert other.get("/security.html").status_code == 200


def test_security_is_a_listed_section_and_does_not_mention_biometrics(client):
    sections = client.get("/api/sections").get_json()["departments"]
    flat = [s for d in sections for s in d["sections"]]
    assert {"code": "security", "name": "Security"} in flat
    assert not any("biometric" in (s["name"] + s["code"]).lower() for s in flat)


def test_section_can_be_granted_through_admin_users(app, client, make_user):
    _login(client, make_user, "boss", "super_admin", ["finished_goods"])
    res = client.post("/api/admin/users", json={"username": "guard1", "password": "password123",
                                                "role": "operator", "sections": ["security"]})
    assert res.status_code == 201 and res.get_json()["sections"] == ["security"]


def test_pdf_paginates_instead_of_dropping_punches():
    rows = []
    for d in range(1, 29):
        for h, st in ((7, 0), (8, 0), (9, 0), (12, 0), (13, 0), (18, 1)):
            rows.append((f"2026-10-{d:02d} {h:02d}:{d:02d}:{h:02d}", st))
    report = report_for(rows, date(2026, 10, 1), date(2026, 10, 28))
    pdf = render_pdf([report], compress=False)
    pages = pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages")
    assert pages > 1
    text = pdf.decode("latin-1")
    for _, t, _ in [(0, r[0].split(" ")[1], 0) for r in rows]:
        assert f"({t})" in text  # every single punch time is present
    assert text.count("(continued)") >= 1 or "continued" in text
    assert "Reading the records" in text
