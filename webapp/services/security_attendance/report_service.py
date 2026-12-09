"""
The ONE authoritative attendance calculation. Everything user-visible — web
preview, print, PDF, Excel, Word — is rendered from the report model this
module builds, so the formats can never disagree.

Rules:
  * device status 0 = check-in, 1 = check-out; any other status is kept,
    shown in the note and counted as a punch, but never interpreted.
  * punches are paired into WORK PERIODS (one per shift worked). Only a
    CHECK-IN can start a period; its clock time picks the shift (Attendance
    Settings: Day 05:00-17:30, Night 17:30-05:00 by default) and the work date
    (an after-midnight Night check-in belongs to the previous evening).
    A check-out never starts a shift and never changes one: it closes the
    latest period it can plausibly belong to (<= MAX_PERIOD_SPAN after its
    first punch) — so 07:45 IN / 18:00 OUT is one Day record and
    18:00 IN / 04:55 OUT is one Night record. A check-out with nothing to
    close is kept as its own "No check-in" record (no shift, no arrival).
  * a further check-in on the same work date while a period is still open (no
    check-out yet), or in the same shift/work date after a check-out, is an
    extra punch of that period ("Multiple punches"); a check-in of a later
    work date, or of the other shift after a check-out, starts a new period
    (07:00 IN / 17:20 OUT = Day, then 18:00 IN = Night).
  * arrival uses the FIRST check-in of the period, judged by the saved
    Attendance Settings (see settings_service): on time through the cutoff,
    late after it. A period with no check-in has no arrival.
  * a Day period whose first check-in is at or after 12:00:00 is noted
    "PM check-in".
  * "Multiple punches" = more than one check-in or more than one check-out.
  * a covered work date with no period is "No record" — never "Absent": a
    punch log cannot prove absence (weekends, leave, shifts are unknown).
  * report rows are grouped by WORK DATE, so a Night shift that ends after the
    period boundary (31 Oct 18:00 -> 01 Nov 04:55) stays whole in October and
    its check-out is not turned into a November record. Punches are loaded
    with a margin outside the period so pairing is always safe.
  * "Days with records" = distinct work dates that have at least one period
    (a Day + Night on the same work date is one day, two arrivals).
    "On-time"/"Late" = arrivals (one per period). "Total punches" = every real
    punch belonging to the listed periods; nothing is dropped or invented.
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
from webapp.services.security_attendance import settings_service
from webapp.services.security_attendance.parsers import STATUS_CHECK_IN, STATUS_CHECK_OUT
from webapp.services.security_attendance.settings_service import ARRIVAL_LATE, ARRIVAL_ON_TIME

# The longest a single work period may run: a check-out/extra punch further
# than this from the period's first punch is not attached to it.
MAX_PERIOD_SPAN = timedelta(hours=18)
PM_THRESHOLD = time(12, 0, 0)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December")
MONTH_ABBR = tuple(m[:3] for m in MONTH_NAMES)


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


def _stamp(at, work_date):
    """Check time; a punch on another calendar date than the work date carries its date."""
    clock = at.strftime("%H:%M:%S")
    return clock if at.date() == work_date else f"{at.day:02d} {MONTH_ABBR[at.month - 1]} {clock}"


def pair_work_periods(punches, rules):
    """
    Pair one employee's punches ({"at", "status"}, any order) into work periods.
    Pure and deterministic; the raw punches are only read.
    """
    periods, cur = [], None
    for p in sorted(punches, key=lambda x: x["at"]):
        at, status = p["at"], p["status"]
        if status == STATUS_CHECK_IN:
            shift, work_date, _ = settings_service.classify_check_in(at, rules)
            if cur is not None and cur["ins"]:
                # still open (no check-out): another check-in of the SAME work date is an extra punch
                # (a 19:08 "IN" after a 07:57 "IN" is a mis-coded leave); a later work date starts a new period.
                open_period = (not cur["outs"] and cur["work_date"] == work_date
                               and at - cur["anchor"] <= MAX_PERIOD_SPAN)
                same_shift = cur["shift"] == shift and cur["work_date"] == work_date
                if open_period or (cur["outs"] and same_shift):
                    cur["ins"].append(at)
                    continue
            cur = {"shift": shift, "work_date": work_date, "anchor": at, "ins": [at], "outs": [], "other": []}
            periods.append(cur)
        else:
            # a check-out (or unsupported status) never starts a shift: it joins the latest period it can
            # belong to, otherwise it is kept alone as a "No check-in" record on its own calendar date.
            if cur is None or at - cur["anchor"] > MAX_PERIOD_SPAN:
                cur = {"shift": None, "work_date": at.date(), "anchor": at, "ins": [], "outs": [], "other": []}
                periods.append(cur)
            if status == STATUS_CHECK_OUT:
                cur["outs"].append(at)
            else:
                cur["other"].append(p)
    return periods


def build_period_row(period, rules):
    work_date = period["work_date"]
    ins, outs, other = period["ins"], period["outs"], period["other"]
    arrival = settings_service.classify_check_in(ins[0], rules)[2] if ins else None
    notes = []
    if ins and period["shift"] == settings_service.SHIFT_DAY and ins[0].time() >= PM_THRESHOLD:
        notes.append("PM check-in")
    if not ins:
        notes.append("No check-in")
    if not outs:
        notes.append("No check-out")
    if len(ins) > 1 or len(outs) > 1:
        notes.append("Multiple punches")
    for p in other:
        notes.append(f"Unsupported status {p['status']} at {_fmt_time(p['at'].time())}")
    return {
        "date": work_date.isoformat(), "date_label": _fmt_date(work_date), "weekday": WEEKDAYS[work_date.weekday()],
        "shift": period["shift"], "check_in": [_stamp(t, work_date) for t in ins],
        "check_out": [_stamp(t, work_date) for t in outs],
        "arrival": arrival, "notes": notes, "punch_count": len(ins) + len(outs) + len(other), "has_record": True,
    }


def build_no_record_row(day, carried_from=None):
    note = "No record"
    if carried_from is not None:
        note = f"No record; night shift of {_fmt_date(carried_from)} ended"
    return {
        "date": day.isoformat(), "date_label": _fmt_date(day), "weekday": WEEKDAYS[day.weekday()], "shift": None,
        "check_in": [], "check_out": [], "arrival": None, "notes": [note], "punch_count": 0, "has_record": False,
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
    """
    One query -> {user_id: [punch dicts]} plus coverage facts. Loads a margin
    around the period (a day before, two after) so a Night shift that crosses
    the period boundary is paired whole; rows are then kept by WORK date.
    """
    first, last = _coverage()
    lo = datetime.combine(start - timedelta(days=1), time.min)
    hi = datetime.combine(end + timedelta(days=2), time.min)
    by_user = {}
    rows = (db.session.query(SecurityAttendancePunch.device_user_id, SecurityAttendancePunch.punched_at,
                             SecurityAttendancePunch.status_code)
            .filter(SecurityAttendancePunch.punched_at >= lo, SecurityAttendancePunch.punched_at < hi).all())
    for user_id, at, status in rows:
        by_user.setdefault(user_id, []).append({"at": at, "status": status})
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


SHIFT_FILTERS = {"all": None, "day": settings_service.SHIFT_DAY, "night": settings_service.SHIFT_NIGHT}
SHIFT_LABELS = {"all": "All Shifts", "day": "Day Shift", "night": "Night Shift"}
SORTS = ("date_asc", "date_desc", "day_first", "night_first")


class ReportOptionError(ValueError):
    """An unknown shift or sort value (never guessed at)."""


def normalise_shift(value):
    value = "all" if value in (None, "") else str(value).strip().lower()
    if value not in SHIFT_FILTERS:
        raise ReportOptionError("Shift must be all, day or night.")
    return value


def normalise_sort(value):
    value = "date_asc" if value in (None, "") else str(value).strip().lower()
    if value not in SORTS:
        raise ReportOptionError("Sort must be date_asc, date_desc, day_first or night_first.")
    return value


def sort_rows(rows, sort):
    """Order report rows. Shift sorts group by shift, then work date ascending; rows with no shift go last."""
    if sort == "date_asc":
        return rows
    if sort == "date_desc":
        return sorted(rows, key=lambda r: r["date"], reverse=True)
    first = settings_service.SHIFT_DAY if sort == "day_first" else settings_service.SHIFT_NIGHT
    rank = lambda r: 2 if r["shift"] is None else (0 if r["shift"] == first else 1)
    return sorted(rows, key=lambda r: (rank(r), r["date"]))


def build_employee_report(employee, punches, period, coverage, sources, rules=None, shift="all", sort="date_asc"):
    """
    employee: {"user_id", "name", "matched"}; punches: this employee's punches
    around the period (a list of {"at","status"}; a {date: [punches]} map is
    also accepted); period: (start, end, title); coverage: (first_at, last_at)
    of ALL imported punches; sources: source filenames for the period;
    rules: saved Attendance Settings (defaults when omitted).
    """
    rules = rules or settings_service.DEFAULT_RULES
    shift, sort = normalise_shift(shift), normalise_sort(sort)
    wanted = SHIFT_FILTERS[shift]
    if isinstance(punches, dict):
        punches = [p for day_punches in punches.values() for p in day_punches]
    start, end, title = period
    first_at, last_at = coverage
    summary = {"days_with_records": 0, "days_without_records": 0, "on_time": 0, "late": 0, "total_punches": 0}
    days, cov_start, cov_end = [], None, None
    if first_at is not None:
        cov_start, cov_end = max(start, first_at.date()), min(end, last_at.date())
    if cov_start is not None and cov_start <= cov_end:
        periods = pair_work_periods(punches, rules)
        by_work_date = {}
        for pr in periods:
            by_work_date.setdefault(pr["work_date"], []).append(pr)
        day = cov_start
        while day <= cov_end:
            todays = sorted(by_work_date.get(day, []), key=lambda x: x["anchor"])
            if wanted:
                # Shift filter: only that shift's work periods; no-record and orphan rows are not shown.
                todays = [pr for pr in todays if pr["shift"] == wanted]
            if todays:
                rows = [build_period_row(pr, rules) for pr in todays]
            elif wanted:
                rows = []
            else:
                # punches ON this calendar date that close the previous evening's Night shift
                carried = any(pr["work_date"] == day - timedelta(days=1) and any(t.date() == day for t in pr["outs"])
                              for pr in by_work_date.get(day - timedelta(days=1), []))
                rows = [build_no_record_row(day, day - timedelta(days=1) if carried else None)]
            for row in rows:
                if day == cov_end and cov_end < end:
                    row["notes"].append("Partial day")
                row["note_text"] = "; ".join(row["notes"]) if row["notes"] else "-"
                days.append(row)
                if row["arrival"] == ARRIVAL_ON_TIME:
                    summary["on_time"] += 1
                elif row["arrival"] == ARRIVAL_LATE:
                    summary["late"] += 1
                summary["total_punches"] += row["punch_count"]
            if todays:
                summary["days_with_records"] += 1
            else:
                summary["days_without_records"] += 1
            day += timedelta(days=1)
    else:
        cov_start = cov_end = None
    days = sort_rows(days, sort)
    shown = range_label(cov_start, cov_end) if cov_start else "No imported data in this period"
    rules_info = rules.to_dict()
    shift_label = SHIFT_LABELS[shift]
    without_label = "Days without records" if not wanted else f"Days without {shift_label} records"
    footnote = (
        f"Source: {', '.join(sources) if sources else 'no imported attendance file covers this period'}. "
        f"Device status 0 is treated as check-in and 1 as check-out (inferred, not independently confirmed). "
        f"All punches are preserved. Attendance rules - {rules_info['day_text']}; {rules_info['night_text']}. "
        f"The check-in decides the shift (a check-out never starts one) and the first check-in of a shift decides "
        f"arrival; after-midnight Night check-ins belong to the previous evening's work date. "
        f"Days without records include weekends and are not confirmed absences."
    )
    if wanted:
        footnote += (f" Filtered to {shift_label}: only {shift_label} work periods are listed and counted; "
                     f"'{without_label}' counts days in the covered range with no {shift_label} record.")
    extra = _period_notes(title, start, end, cov_start, cov_end, last_at) if cov_start else []
    if extra:
        footnote += " " + " ".join(extra)
    return {
        "employee": employee,
        "period": {"title": title, "start": start.isoformat(), "end": end.isoformat(),
                   "covered_start": cov_start.isoformat() if cov_start else None,
                   "covered_end": cov_end.isoformat() if cov_end else None, "range_label": shown},
        "meta_line": f"User ID: {employee['user_id']}   |   {title}   |   {shown}" + (f"   |   Shift: {shift_label}" if wanted else ""),
        "kicker": "BIOMETRIC ATTENDANCE REPORT" + (f" - {shift_label.upper()}" if wanted else ""),
        "shift_filter": {"value": shift, "label": shift_label}, "sort": sort,
        "labels": {"days_without_records": without_label},
        "empty_message": (f"No {shift_label} records for this period." if wanted and not days else None),
        "summary": summary, "days": days, "footnote": footnote, "sources": sources,
        "rules": rules_info,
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


def build_reports(month=None, date_from=None, date_to=None, user_id=None, search=None, shift="all", sort="date_asc"):
    """Reports for one employee (user_id) or everyone, from the same stored punches."""
    shift, sort = normalise_shift(shift), normalise_sort(sort)
    period = resolve_period(month, date_from, date_to)
    by_user, first_at, last_at = load_period_data(period[0], period[1])
    in_period = [uid for uid, rows in by_user.items() if any(period[0] <= r["at"].date() <= period[1] for r in rows)]
    people = list_employees(in_period)
    if user_id is not None:
        people = [p for p in people if p["user_id"] == str(user_id)]
    if search:
        needle = search.strip().casefold()
        people = [p for p in people if needle in p["name"].casefold() or needle in p["user_id"].casefold()]
    sources = _source_files(period[0], period[1])
    rules = settings_service.get_rules()
    reports = [build_employee_report(p, by_user.get(p["user_id"], []), period, (first_at, last_at), sources, rules, shift, sort)
               for p in people]
    if SHIFT_FILTERS[shift] and user_id is None:
        # A shift filter is an inclusion filter for the all-employees list: nobody with zero work periods
        # of that shift is listed (or reported). An explicitly chosen employee is still reported.
        reports = [r for r in reports if r["summary"]["days_with_records"] > 0]
    return reports


def overview_row(report):
    s = report["summary"]
    return {
        "user_id": report["employee"]["user_id"], "name": report["employee"]["name"],
        "matched": report["employee"]["matched"], "days_with_records": s["days_with_records"],
        "days_without_records": s["days_without_records"], "on_time": s["on_time"], "late": s["late"],
        "total_punches": s["total_punches"], "labels": report["labels"],
    }
