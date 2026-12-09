"""
Security attendance: configurable Day/Night shift rules, work dates,
cross-midnight pairing, month boundaries, settings persistence/validation,
authorization, historical recalculation and renderer agreement.
All data is synthetic.
"""
import io
from datetime import date, datetime, time

import pytest

from tests.test_security_attendance import BASE, _login, _post, make_attlog
from webapp.extensions import db
from webapp.models.security_attendance import SecurityAttendancePunch, SecurityAttendanceSettings
from webapp.services.security_attendance import report_service, settings_service
from webapp.services.security_attendance.render_pdf import render_pdf
from webapp.services.security_attendance.settings_service import AttendanceRules, classify_check_in

R = settings_service.DEFAULT_RULES


def dt(ts):
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")


def report(rows, start, end, rules=None):
    punches = [{"at": dt(ts), "status": st} for ts, st in rows]
    times = [p["at"] for p in punches]
    return report_service.build_employee_report(
        {"user_id": "1", "name": "T", "matched": True}, punches, (start, end, "Period"),
        (min(times), max(times)), ["x.dat"], rules)


def rows_of(r):
    return [(d["date"], d["shift"], d["check_in"], d["check_out"], d["arrival"], d["note_text"]) for d in r["days"]]


# ---------- exact boundaries ----------

@pytest.mark.parametrize("clock,shift,arrival", [
    ("05:00:00", "Day", "On time"), ("06:30:00", "Day", "On time"), ("07:30:00", "Day", "On time"),
    ("08:15:00", "Day", "On time"), ("08:15:01", "Day", "Late"), ("10:00:00", "Day", "Late"),
    ("16:38:00", "Day", "Late"), ("17:29:59", "Day", "Late"),
    ("17:30:00", "Night", "On time"), ("18:00:00", "Night", "On time"), ("18:08:00", "Night", "On time"),
    ("18:30:00", "Night", "On time"), ("18:30:01", "Night", "Late"), ("19:06:00", "Night", "Late"),
    ("23:59:59", "Night", "Late"),
])
def test_exact_same_day_boundaries(clock, shift, arrival):
    got = classify_check_in(dt(f"2026-10-12 {clock}"), R)
    assert got == (shift, date(2026, 10, 12), arrival)


@pytest.mark.parametrize("clock", ["00:00:00", "02:00:00", "04:59:59"])
def test_after_midnight_check_in_is_previous_evenings_late_night_shift(clock):
    shift, work_date, arrival = classify_check_in(dt(f"2026-10-13 {clock}"), R)
    assert (shift, work_date, arrival) == ("Night", date(2026, 10, 12), "Late")


def test_five_oclock_is_day_again_and_whole_clock_is_covered_without_overlap():
    assert classify_check_in(dt("2026-10-13 05:00:00"), R)[:2] == ("Day", date(2026, 10, 13))
    seen = set()
    for sec in range(0, 86400, 30):
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        shift = classify_check_in(datetime(2026, 10, 13, h, m, s), R)[0]
        assert shift in ("Day", "Night")
        seen.add(shift)
    assert seen == {"Day", "Night"}


def test_night_lateness_is_built_from_the_work_date_not_the_calendar_clock():
    # naive "time <= 18:30" would call 02:00 on time; the cutoff is the PREVIOUS evening's 18:30
    assert classify_check_in(dt("2026-10-13 02:00:00"), R)[2] == "Late"
    custom = AttendanceRules(time(5, 0), time(8, 15), time(17, 30), time(23, 59, 59))
    assert classify_check_in(dt("2026-10-12 23:59:59"), custom)[2] == "On time"
    assert classify_check_in(dt("2026-10-13 00:00:00"), custom)[2] == "Late"


# ---------- pairing ----------

def test_day_employee_leaving_after_night_boundary_stays_one_day_record():
    for out in ("2026-10-12 18:00:00", "2026-10-12 19:10:00"):
        r = report([("2026-10-12 07:45:00", 0), (out, 1)], date(2026, 10, 12), date(2026, 10, 12))
        assert len(r["days"]) == 1
        d = r["days"][0]
        assert (d["shift"], d["arrival"], d["note_text"]) == ("Day", "On time", "-")
        assert r["summary"]["on_time"] == 1 and r["summary"]["late"] == 0 and r["summary"]["total_punches"] == 2


def test_night_shift_crosses_midnight_into_one_record_on_the_work_date():
    r = report([("2026-10-12 17:55:00", 0), ("2026-10-13 04:58:00", 1)], date(2026, 10, 12), date(2026, 10, 13))
    assert rows_of(r)[0] == ("2026-10-12", "Night", ["17:55:00"], ["13 Oct 04:58:00"], "On time", "-")
    d13 = r["days"][1]
    assert d13["date"] == "2026-10-13" and d13["has_record"] is False  # no fake "No check-in" Tuesday record
    assert "night shift of 12 Oct 2026 ended" in d13["note_text"]
    assert r["summary"]["days_with_records"] == 1 and r["summary"]["total_punches"] == 2


def test_late_night_check_in_with_next_morning_checkout_at_or_after_five():
    r = report([("2026-10-12 18:45:00", 0), ("2026-10-13 05:00:00", 1)], date(2026, 10, 12), date(2026, 10, 12))
    assert rows_of(r) == [("2026-10-12", "Night", ["18:45:00"], ["13 Oct 05:00:00"], "Late", "-")]


def test_morning_checkout_never_creates_a_day_shift():
    r = report([("2026-10-12 18:00:00", 0), ("2026-10-13 04:55:00", 1)], date(2026, 10, 12), date(2026, 10, 13))
    assert [d["shift"] for d in r["days"] if d["has_record"]] == ["Night"]


def test_two_real_shifts_on_one_work_date_are_not_merged():
    rows = [("2026-10-12 07:00:00", 0), ("2026-10-12 17:20:00", 1), ("2026-10-12 18:00:00", 0), ("2026-10-13 04:50:00", 1)]
    r = report(rows, date(2026, 10, 12), date(2026, 10, 12))
    assert rows_of(r) == [("2026-10-12", "Day", ["07:00:00"], ["17:20:00"], "On time", "-"),
                          ("2026-10-12", "Night", ["18:00:00"], ["13 Oct 04:50:00"], "On time", "-")]
    s = r["summary"]
    assert (s["days_with_records"], s["on_time"], s["late"], s["total_punches"]) == (1, 2, 0, 4)


def test_extra_punches_do_not_become_fake_shifts():
    # the real reference pattern: a mis-coded evening "IN" after the morning IN (no check-out)
    r = report([("2026-10-06 07:57:34", 0), ("2026-10-06 19:08:34", 0)], date(2026, 10, 6), date(2026, 10, 6))
    assert rows_of(r) == [("2026-10-06", "Day", ["07:57:34", "19:08:34"], [], "On time", "No check-out; Multiple punches")]
    # extra check-out after the real one stays in the same record
    r = report([("2026-10-12 07:45:00", 0), ("2026-10-12 17:00:00", 1), ("2026-10-12 18:00:00", 1)],
               date(2026, 10, 12), date(2026, 10, 12))
    assert len(r["days"]) == 1 and r["days"][0]["note_text"] == "Multiple punches"
    # a mid-day out/in pair of the same shift joins one record
    r = report([("2026-10-12 07:45:00", 0), ("2026-10-12 12:00:00", 1), ("2026-10-12 13:00:00", 0), ("2026-10-12 17:00:00", 1)],
               date(2026, 10, 12), date(2026, 10, 12))
    assert len(r["days"]) == 1 and r["summary"]["on_time"] == 1


def test_night_in_without_next_morning_checkout_and_next_day_day_shift():
    r = report([("2026-10-14 18:08:02", 0), ("2026-10-15 07:42:40", 0)], date(2026, 10, 14), date(2026, 10, 15))
    assert [(d["date"], d["shift"], d["note_text"]) for d in r["days"]] == [
        ("2026-10-14", "Night", "No check-out"), ("2026-10-15", "Day", "No check-out")]


def test_unrelated_far_apart_punches_are_not_paired():
    r = report([("2026-10-12 07:30:00", 0), ("2026-10-13 04:50:00", 1)], date(2026, 10, 12), date(2026, 10, 13))
    day, orphan = [d for d in r["days"] if d["has_record"]]
    assert day["note_text"] == "No check-out"
    assert (orphan["shift"], orphan["arrival"], orphan["note_text"]) == (None, None, "No check-in")


def test_orphan_morning_checkout_is_no_check_in_not_a_day_shift():
    r = report([("2026-10-13 04:50:00", 1)], date(2026, 10, 13), date(2026, 10, 13))
    assert rows_of(r) == [("2026-10-13", None, [], ["04:50:00"], None, "No check-in")]
    assert r["summary"]["on_time"] == 0 and r["summary"]["late"] == 0


def test_unknown_status_is_kept_flagged_and_never_starts_a_shift():
    r = report([("2026-10-12 07:45:00", 0), ("2026-10-12 18:30:00", 2), ("2026-10-12 19:00:00", 1)],
               date(2026, 10, 12), date(2026, 10, 12))
    assert len(r["days"]) == 1
    assert "Unsupported status 2 at 18:30:00" in r["days"][0]["note_text"] and r["summary"]["total_punches"] == 3
    r = report([("2026-10-12 19:00:00", 2)], date(2026, 10, 12), date(2026, 10, 12))
    assert r["days"][0]["shift"] is None and r["days"][0]["arrival"] is None and r["summary"]["on_time"] == 0


# ---------- month boundaries ----------

def _store(punches, user="20"):
    batch = __import__("webapp.models.security_attendance", fromlist=["x"]).SecurityAttendanceImport(files_json="[]")
    db.session.add(batch)
    db.session.flush()
    for ts, st in punches:
        db.session.add(SecurityAttendancePunch(import_id=batch.id, device_user_id=user, punched_at=dt(ts),
                                               status_code=st, verify_mode=1, field5=15, field6=0))
    db.session.commit()


def test_october_report_holds_the_whole_31_oct_night_shift_and_november_does_not_repeat_it(app):
    with app.app_context():
        _store([("2026-10-31 18:00:00", 0), ("2026-11-01 04:55:00", 1), ("2026-11-02 07:30:00", 0)])
        (oct_r,) = report_service.build_reports(month="2026-10", user_id="20")
        night = [d for d in oct_r["days"] if d["has_record"]]
        assert [(d["date"], d["shift"], d["check_in"], d["check_out"]) for d in night] == [
            ("2026-10-31", "Night", ["18:00:00"], ["01 Nov 04:55:00"])]
        assert oct_r["summary"]["total_punches"] == 2
        (nov_r,) = report_service.build_reports(month="2026-11", user_id="20")
        assert not any(d["shift"] == "Night" for d in nov_r["days"])
        first = nov_r["days"][0]
        assert first["date"] == "2026-11-01" and first["has_record"] is False
        assert nov_r["summary"]["total_punches"] == 1  # only the 2 Nov Day check-in


def test_october_1_checkout_of_a_september_30_night_is_not_an_october_day_shift(app):
    with app.app_context():
        _store([("2026-09-30 18:10:00", 0), ("2026-10-01 04:40:00", 1), ("2026-10-02 07:45:00", 0)])
        (r,) = report_service.build_reports(month="2026-10", user_id="20")
        assert all(d["shift"] != "Day" or d["date"] != "2026-10-01" for d in r["days"])
        assert r["days"][0]["date"] == "2026-10-01" and r["days"][0]["has_record"] is False
        (sep,) = report_service.build_reports(month="2026-09", user_id="20")
        assert sep["days"][-1]["shift"] == "Night" and sep["days"][-1]["check_out"] == ["01 Oct 04:40:00"]


# ---------- settings validation / persistence / recalculation ----------

@pytest.fixture
def sec(app, client, make_user):
    _login(client, make_user, "sec_mgr", "manager", ["security"])
    return client


GOOD = {"day_start": "05:00", "day_late": "08:15", "night_start": "17:30", "night_late": "18:30"}


def test_defaults_when_nothing_saved(sec):
    got = sec.get(BASE + "/settings").get_json()
    assert (got["day_start"], got["day_late"], got["night_start"], got["night_late"]) == ("05:00:00", "08:15:00", "17:30:00", "18:30:00")
    assert got["day_text"] == "Day Shift: 05:00-17:30, late after 08:15"
    assert got["night_text"] == "Night Shift: 17:30-05:00 next day, late after 18:30"
    assert SecurityAttendanceSettings.query.count() == 0


@pytest.mark.parametrize("patch", [
    {"day_start": "17:30"}, {"day_start": "18:00"}, {"day_late": "04:59"}, {"day_late": "17:30"}, {"day_late": "18:00"},
    {"night_late": "17:00"}, {"night_late": "24:00"}, {"night_start": "04:00"}, {"day_start": "banana"},
    {"day_late": ""}, {"night_late": "25:61"},
])
def test_invalid_settings_are_rejected_and_not_persisted(sec, patch):
    res = sec.put(BASE + "/settings", json={**GOOD, **patch})
    assert res.status_code == 400 and res.get_json()["error"] and res.get_json()["errors"]
    assert SecurityAttendanceSettings.query.count() == 0
    assert sec.get(BASE + "/settings").get_json()["day_late"] == "08:15:00"


def test_missing_fields_and_non_json_are_rejected(sec):
    assert sec.put(BASE + "/settings", json={"day_start": "05:00"}).status_code == 400
    assert sec.put(BASE + "/settings", data="nope", content_type="text/plain").status_code == 400


def test_settings_persist_in_the_database_and_are_audited(sec, app):
    res = sec.put(BASE + "/settings", json={**GOOD, "day_late": "08:30", "night_late": "19:00"})
    assert res.status_code == 200 and res.get_json()["day_late"] == "08:30:00"
    row = SecurityAttendanceSettings.query.one()
    assert (row.day_late, row.night_late, row.updated_by) == (time(8, 30), time(19, 0), "sec_mgr")
    db.session.expire_all()  # a fresh read, like a restart: the backend is authoritative
    assert settings_service.get_rules().day_late == time(8, 30)
    assert sec.put(BASE + "/settings", json=GOOD).status_code == 200  # second save updates, never duplicates
    assert SecurityAttendanceSettings.query.count() == 1
    from webapp.models.audit_log import AuditLog
    assert AuditLog.query.filter_by(action="security_attendance_settings").count() == 2


def test_changing_settings_recalculates_reports_without_touching_raw_punches(sec):
    log = make_attlog([(20, "2026-10-12 08:20:00", 0), (20, "2026-10-12 18:45:00", 0),
                       (20, "2026-10-14 18:45:00", 0), (20, "2026-10-15 04:55:00", 1)])
    assert _post(sec, "/import", [("a_attlog.dat", log)]).status_code == 201
    before_raw = sorted((p.device_user_id, p.punched_at, p.status_code) for p in SecurityAttendancePunch.query.all())

    def arrivals():
        (r,) = sec.get(BASE + "/report?month=2026-10&user_id=20").get_json()["reports"]
        return [(d["date"], d["shift"], d["arrival"]) for d in r["days"] if d["has_record"]]

    assert arrivals() == [("2026-10-12", "Day", "Late"), ("2026-10-14", "Night", "Late")]
    assert sec.put(BASE + "/settings", json={**GOOD, "day_late": "08:30", "night_late": "19:00"}).status_code == 200
    assert arrivals() == [("2026-10-12", "Day", "On time"), ("2026-10-14", "Night", "On time")]
    assert sorted((p.device_user_id, p.punched_at, p.status_code) for p in SecurityAttendancePunch.query.all()) == before_raw
    ov = sec.get(BASE + "/overview?month=2026-10").get_json()["rows"][0]
    assert (ov["on_time"], ov["late"]) == (2, 0)


def test_screen_all_employees_and_every_export_agree(sec):
    log = make_attlog([(20, "2026-10-12 18:05:00", 0), (20, "2026-10-13 04:58:00", 1),
                       (20, "2026-10-14 07:45:00", 0), (20, "2026-10-14 18:00:00", 1)])
    assert _post(sec, "/import", [("a_attlog.dat", log)]).status_code == 201
    (rep,) = sec.get(BASE + "/report?month=2026-10&user_id=20").get_json()["reports"]
    ov = sec.get(BASE + "/overview?month=2026-10").get_json()["rows"][0]
    s = rep["summary"]
    assert {k: ov[k] for k in s} == s and (s["on_time"], s["late"]) == (2, 0)
    assert [(d["shift"], d["check_out"]) for d in rep["days"] if d["has_record"]] == [("Night", ["13 Oct 04:58:00"]), ("Day", ["18:00:00"])]
    pdf = sec.get(BASE + "/report.pdf?month=2026-10&user_id=20")
    assert pdf.status_code == 200 and pdf.data.startswith(b"%PDF")
    text = render_pdf([rep], compress=False).decode("latin-1")
    for needle in ("(Shift)", "(Night)", "(Day)", "(13 Oct 04:58:00)", "Night Shift: 17:30-05:00 next day, late after 18:30"):
        assert needle in text, needle
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(sec.get(BASE + "/report.xlsx?month=2026-10&user_id=20").data))
    cells = [c.value for row in wb.active.iter_rows() for c in row if c.value is not None]
    assert "Shift" in cells and "Night" in cells and "13 Oct 04:58:00" in cells
    assert any("Night Shift: 17:30-05:00 next day, late after 18:30" in str(c) for c in cells)
    try:
        from docx import Document
    except ImportError:
        return
    doc = Document(io.BytesIO(sec.get(BASE + "/report.docx?month=2026-10&user_id=20").data))
    words = " ".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
    assert "Shift" in words and "Night" in words and "13 Oct 04:58:00" in words
    assert "Night Shift: 17:30-05:00 next day, late after 18:30" in words


def test_report_footnote_uses_the_saved_rules_not_a_hard_coded_one(sec):
    sec.put(BASE + "/settings", json={**GOOD, "day_late": "09:00", "night_start": "18:00", "night_late": "19:00"})
    _post(sec, "/import", [("a_attlog.dat", make_attlog([(20, "2026-10-12 07:00:00", 0)]))])
    (rep,) = sec.get(BASE + "/report?month=2026-10&user_id=20").get_json()["reports"]
    assert "Day Shift: 05:00-18:00, late after 09:00" in rep["footnote"]
    assert "Night Shift: 18:00-05:00 next day, late after 19:00" in rep["footnote"]
    assert "08:15" not in rep["footnote"]


# ---------- authorization ----------

def test_settings_require_login_and_the_security_grant(client, make_user):
    assert client.get(BASE + "/settings").status_code == 401
    assert client.put(BASE + "/settings", json=GOOD).status_code == 401
    _login(client, make_user, "sp_mgr", "manager", ["spare_parts"])
    for method in ("get", "put"):
        res = getattr(client, method)(BASE + "/settings", **({"json": GOOD} if method == "put" else {}))
        assert res.status_code in (401, 403)
    assert SecurityAttendanceSettings.query.count() == 0


def test_super_admin_keeps_normal_access(client, make_user):
    from webapp.services import section_access_service as sas
    make_user("root", "password123", "super_admin")
    sas.ensure_seeded()
    assert client.post("/api/login", json={"username": "root", "password": "password123", "section": "security"}).status_code == 200
    assert client.get(BASE + "/settings").status_code == 200
    assert client.put(BASE + "/settings", json=GOOD).status_code == 200


def test_client_supplied_shift_or_arrival_is_ignored(sec):
    res = sec.put(BASE + "/settings", json={**GOOD, "shift": "night", "arrival": "on_time", "work_date": "2020-01-01"})
    assert res.status_code == 200 and "shift" not in res.get_json()
    _post(sec, "/import", [("a_attlog.dat", make_attlog([(20, "2026-10-12 10:00:00", 0)]))])
    (rep,) = sec.get(BASE + "/report?month=2026-10&user_id=20&shift_override=night&arrival=on_time").get_json()["reports"]
    assert [(d["shift"], d["arrival"]) for d in rep["days"] if d["has_record"]] == [("Day", "Late")]
