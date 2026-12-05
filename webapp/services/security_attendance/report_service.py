"""
The ONE authoritative attendance calculation. Everything user-visible — web
preview, print, PDF, Excel, Word — is rendered from the report model this
module builds, so the formats can never disagree.

Rules (from the William Chiro reference report):
  * device status 0 = check-in, 1 = check-out; any other status is kept,
    shown in the note and counted as a punch, but never interpreted.
  * arrival uses the FIRST check-in of the day: <= 08:15:00 is On time,
    > 08:15:00 (08:15:01 onwards) is Late. A day with no check-in has no
    arrival classification.
  * a first check-in at or after 12:00:00 is noted "PM check-in".
  * "Multiple punches" = more than one check-in or more than one check-out.
  * a covered date with no punch is "No record" — never "Absent": a punch
    log cannot prove absence (weekends, leave, shifts are unknown).
  * only dates the imported data covers are listed. Coverage runs from the
    earliest to the latest punch date imported, clipped to the period, so a
    half-exported month is not padded with fake "no record" days. The last
    covered day is "Partial day" when the period continues beyond it.
"""
import calendar
from datetime import date, datetime, time, timedelta

from sqlalchemy import func

from webapp.extensions import db
from webapp.models.security_attendance import SecurityAttendanceEmployee, SecurityAttendancePunch
from webapp.services.security_attendance.parsers import STATUS_CHECK_IN, STATUS_CHECK_OUT

LATE_CUTOFF = time(8, 15, 0)
PM_THRESHOLD = time(12, 0, 0)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December")
MONTH_ABBR = tuple(m[:3] for m in MONTH_NAMES)
ARRIVAL_ON_TIME = "On time"
ARRIVAL_LATE = "Late"


class ReportPeriodError(ValueError):
    pass


def _fmt_time(t):
    return t.strftime("%H:%M:%S")


def _fmt_date(d):
    return f"{d.day:02d} {MONTH_ABBR[d.month - 1]} {d.year}"


def range_label(start, end):
    """'01 Nov - 26 Nov 2026' (or with both years when they differ)."""
    if start.year == end.year:
        return f"{start.day:02d} {MONTH_ABBR[start.month - 1]} - {end.day:02d} {MONTH_ABBR[end.month - 1]} {end.year}"
    return f"{_fmt_date(start)} - {_fmt_date(end)}"


def resolve_period(month=None, date_from=None, date_to=None):
    """-> (start, end, title). `month` is 'YYYY-MM'."""
    try:
        if month:
            year, mon = (int(x) for x in month.split("-"))
            start = date(year, mon, 1)
            end = date(year, mon, calendar.monthrange(year, mon)[1])
            return start, end, f"{MONTH_NAMES[mon - 1]} {year}"
        if date_from and date_to:
            start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
            if end < start:
                raise ReportPeriodError("Date To must not be before Date From.")
            if (end - start).days > 366:
                raise ReportPeriodError("A report can cover at most one year.")
            return start, end, "Custom range"
    except (ValueError, IndexError):
        raise ReportPeriodError("Invalid month or date.") from None
    raise ReportPeriodError("Choose a month, or both Date From and Date To.")


def build_day(day, punches):
    """punches: this employee's punches on `day` (any order)."""
    ordered = sorted(punches, key=lambda p: p["at"])
    ins = [p["at"].time() for p in ordered if p["status"] == STATUS_CHECK_IN]
    outs = [p["at"].time() for p in ordered if p["status"] == STATUS_CHECK_OUT]
    other = [p for p in ordered if p["status"] not in (STATUS_CHECK_IN, STATUS_CHECK_OUT)]
    notes = []
    arrival = None
    if ins:
        arrival = ARRIVAL_ON_TIME if ins[0] <= LATE_CUTOFF else ARRIVAL_LATE
        if ins[0] >= PM_THRESHOLD:
            notes.append("PM check-in")
    if ordered:
        if not ins:
            notes.append("No check-in")
        if not outs:
            notes.append("No check-out")
        if len(ins) > 1 or len(outs) > 1:
            notes.append("Multiple punches")
        for p in other:
            notes.append(f"Unsupported status {p['status']} at {_fmt_time(p['at'].time())}")
    else:
        notes.append("No record")
    return {
        "date": day.isoformat(), "date_label": _fmt_date(day), "weekday": WEEKDAYS[day.weekday()],
        "check_in": [_fmt_time(t) for t in ins], "check_out": [_fmt_time(t) for t in outs],
        "arrival": arrival, "notes": notes, "punch_count": len(ordered), "has_record": bool(ordered),
    }


def _coverage():
    first, last = db.session.query(func.min(SecurityAttendancePunch.punched_at),
                                   func.max(SecurityAttendancePunch.punched_at)).one()
    return first, last


def _source_files(start, end):
    lo = datetime.combine(start, time.min)
    hi = datetime.combine(end + timedelta(days=1), time.min)
    rows = (db.session.query(SecurityAttendancePunch.source_file)
            .filter(SecurityAttendancePunch.punched_at >= lo, SecurityAttendancePunch.punched_at < hi)
            .distinct().all())
    return sorted(r[0] for r in rows if r[0])


def _sort_key(user_id):
    return (0, int(user_id), user_id) if user_id.isdigit() else (1, 0, user_id)


def load_period_data(start, end):
    """One query for the whole period -> {user_id: {date: [punch dicts]}} plus coverage facts."""
    first, last = _coverage()
    lo = datetime.combine(start, time.min)
    hi = datetime.combine(end + timedelta(days=1), time.min)
    by_user = {}
    rows = (db.session.query(SecurityAttendancePunch.device_user_id, SecurityAttendancePunch.punched_at,
                             SecurityAttendancePunch.status_code)
            .filter(SecurityAttendancePunch.punched_at >= lo, SecurityAttendancePunch.punched_at < hi).all())
    for user_id, at, status in rows:
        by_user.setdefault(user_id, {}).setdefault(at.date(), []).append({"at": at, "status": status})
    return by_user, first, last


def _period_notes(title, start, end, cov_start, cov_end, last_at):
    """Sentences that explain data coverage in the 'Reading the records' footnote."""
    notes = []
    if cov_end < end:
        month = MONTH_NAMES[cov_end.month - 1]
        notes.append(f"{month} {cov_end.day} is partial; export ends at {_fmt_time(last_at.time())}.")
        nxt = cov_end + timedelta(days=1)
        notes.append(_not_included(nxt, end))
    if cov_start > start:
        notes.append(_not_included(start, cov_start - timedelta(days=1)))
    return notes


def _not_included(a, b):
    if a.month == b.month:
        span = f"{MONTH_NAMES[a.month - 1]} {a.day}" + (f"-{b.day}" if b.day != a.day else "")
    else:
        span = f"{MONTH_NAMES[a.month - 1]} {a.day} - {MONTH_NAMES[b.month - 1]} {b.day}"
    verb = "is" if a == b else "are"
    return f"{span} {verb} not included."


def build_employee_report(employee, days_map, period, coverage, sources):
    """
    employee: {"user_id", "name", "matched"}; days_map: {date: [punches]};
    period: (start, end, title); coverage: (first_at, last_at) of ALL imported punches;
    sources: source filenames for the period.
    """
    start, end, title = period
    first_at, last_at = coverage
    summary = {"days_with_records": 0, "days_without_records": 0, "on_time": 0, "late": 0, "total_punches": 0}
    days, cov_start, cov_end = [], None, None
    if first_at is not None:
        cov_start, cov_end = max(start, first_at.date()), min(end, last_at.date())
    if cov_start is not None and cov_start <= cov_end:
        day = cov_start
        while day <= cov_end:
            row = build_day(day, days_map.get(day, []))
            if day == cov_end and cov_end < end:
                row["notes"].append("Partial day")
            row["note_text"] = "; ".join(row["notes"]) if row["notes"] else "-"
            days.append(row)
            if row["has_record"]:
                summary["days_with_records"] += 1
            else:
                summary["days_without_records"] += 1
            if row["arrival"] == ARRIVAL_ON_TIME:
                summary["on_time"] += 1
            elif row["arrival"] == ARRIVAL_LATE:
                summary["late"] += 1
            summary["total_punches"] += row["punch_count"]
            day += timedelta(days=1)
    else:
        cov_start = cov_end = None
    shown = range_label(cov_start, cov_end) if cov_start else "No imported data in this period"
    footnote = (
        f"Source: {', '.join(sources) if sources else 'no imported attendance file covers this period'}. "
        f"Device status 0 is treated as check-in and 1 as check-out (inferred, not independently confirmed). "
        f"All punches are preserved. First check-in after {_fmt_time(LATE_CUTOFF)} is late. "
        f"Days without records include weekends and are not confirmed absences."
    )
    extra = _period_notes(title, start, end, cov_start, cov_end, last_at) if cov_start else []
    if extra:
        footnote += " " + " ".join(extra)
    return {
        "employee": employee,
        "period": {"title": title, "start": start.isoformat(), "end": end.isoformat(),
                   "covered_start": cov_start.isoformat() if cov_start else None,
                   "covered_end": cov_end.isoformat() if cov_end else None, "range_label": shown},
        "meta_line": f"User ID: {employee['user_id']}   |   {title}   |   {shown}",
        "summary": summary, "days": days, "footnote": footnote, "sources": sources,
        "late_cutoff": _fmt_time(LATE_CUTOFF),
    }


def list_employees(user_ids_with_punches=()):
    """Every known device user, plus any punch ID that has no employee row (unmatched)."""
    people = [{"user_id": e.device_user_id, "name": e.name, "matched": True}
              for e in SecurityAttendanceEmployee.query.all()]
    known = {p["user_id"] for p in people}
    for user_id in user_ids_with_punches:
        if user_id not in known:
            people.append({"user_id": user_id, "name": f"Unmatched ID {user_id}", "matched": False})
    people.sort(key=lambda p: _sort_key(p["user_id"]))
    return people


def build_reports(month=None, date_from=None, date_to=None, user_id=None, search=None):
    """Reports for one employee (user_id) or everyone, from the same stored punches."""
    period = resolve_period(month, date_from, date_to)
    by_user, first_at, last_at = load_period_data(period[0], period[1])
    people = list_employees(by_user.keys())
    if user_id is not None:
        people = [p for p in people if p["user_id"] == str(user_id)]
    if search:
        needle = search.strip().casefold()
        people = [p for p in people if needle in p["name"].casefold() or needle in p["user_id"].casefold()]
    sources = _source_files(period[0], period[1])
    return [build_employee_report(p, by_user.get(p["user_id"], {}), period, (first_at, last_at), sources)
            for p in people]


def overview_row(report):
    s = report["summary"]
    return {
        "user_id": report["employee"]["user_id"], "name": report["employee"]["name"],
        "matched": report["employee"]["matched"], "days_with_records": s["days_with_records"],
        "days_without_records": s["days_without_records"], "on_time": s["on_time"], "late": s["late"],
        "total_punches": s["total_punches"],
    }
