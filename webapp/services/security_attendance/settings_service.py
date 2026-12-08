"""
Attendance Settings: the configurable shift / lateness boundaries, plus the
ONE function that classifies a check-in (shift, work date, arrival).

Raw punches are never touched by anything here; the boundaries only decide how
punches are *read*, so a saved change re-interprets every report (past and
future) with no re-import.

Windows (default 05:00 / 17:30), always covering all 24 hours exactly once:
    Day   : day_start   <= check-in <  night_start
    Night : night_start <= check-in < 24:00   (work date = that evening)
            00:00 <= check-in < day_start     (work date = the PREVIOUS day)
Lateness (a check-in exactly ON the cutoff is still on time):
    Day   : late when  time  > day_late
    Night : late when  stamp > (work date + night_late)   -- built from the work
            date, so a 02:00 check-in is judged against the previous evening.
"""
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from webapp.extensions import db
from webapp.models.security_attendance import SecurityAttendanceSettings

SHIFT_DAY = "Day"
SHIFT_NIGHT = "Night"
ARRIVAL_ON_TIME = "On time"
ARRIVAL_LATE = "Late"
FIELDS = ("day_start", "day_late", "night_start", "night_late")
LABELS = {"day_start": "Day shift begins", "day_late": "Day late after",
          "night_start": "Night shift begins", "night_late": "Night late after"}
LAST_SECOND = time(23, 59, 59)


class SettingsError(ValueError):
    """Carries a list of human-readable problems (`.errors`)."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True)
class AttendanceRules:
    day_start: time = time(5, 0, 0)
    day_late: time = time(8, 15, 0)
    night_start: time = time(17, 30, 0)
    night_late: time = time(18, 30, 0)

    def to_dict(self):
        out = {f: getattr(self, f).strftime("%H:%M:%S") for f in FIELDS}
        out["day_text"] = (f"Day Shift: {fmt_clock(self.day_start)}-{fmt_clock(self.night_start)}, "
                           f"late after {fmt_clock(self.day_late)}")
        out["night_text"] = (f"Night Shift: {fmt_clock(self.night_start)}-{fmt_clock(self.day_start)} next day, "
                             f"late after {fmt_clock(self.night_late)}")
        return out


DEFAULT_RULES = AttendanceRules()


def fmt_clock(t):
    """'05:00' (seconds only when they matter)."""
    return t.strftime("%H:%M") if t.second == 0 else t.strftime("%H:%M:%S")


def parse_clock(value, label):
    if isinstance(value, time):
        return value.replace(microsecond=0)
    text = str(value or "").strip()
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(text, fmt).time()
        except ValueError:
            continue
    raise SettingsError([f"{label}: enter a time as HH:MM."])


def validate(rules):
    """-> list of problems; empty means the windows are deterministic and gap-free."""
    errors = []
    if not rules.day_start < rules.night_start:
        errors.append("Day shift must begin before the night shift begins.")
    if not rules.day_start <= rules.day_late < rules.night_start:
        errors.append("Day late-after time must be at or after the day shift begins and before the night shift begins.")
    if not rules.night_start <= rules.night_late <= LAST_SECOND:
        errors.append("Night late-after time must be at or after the night shift begins and before midnight.")
    return errors


def rules_from_payload(payload):
    payload = payload if isinstance(payload, dict) else {}
    errors, values = [], {}
    for f in FIELDS:
        try:
            values[f] = parse_clock(payload.get(f), LABELS[f])
        except SettingsError as e:
            errors += e.errors
    if errors:
        raise SettingsError(errors)
    rules = AttendanceRules(**values)
    problems = validate(rules)
    if problems:
        raise SettingsError(problems)
    return rules


def get_rules():
    row = SecurityAttendanceSettings.query.get(1)
    if row is None:
        return DEFAULT_RULES
    return AttendanceRules(row.day_start, row.day_late, row.night_start, row.night_late)


def save_rules(payload, user):
    """Validate on the server (authoritative), then persist. Returns (before, after) rule dicts."""
    rules = rules_from_payload(payload)
    before = get_rules().to_dict()
    row = SecurityAttendanceSettings.query.get(1)
    if row is None:
        row = SecurityAttendanceSettings(id=1)
        db.session.add(row)
    row.day_start, row.day_late = rules.day_start, rules.day_late
    row.night_start, row.night_late = rules.night_start, rules.night_late
    row.updated_by = getattr(user, "username", None)
    db.session.flush()
    return before, rules.to_dict()


def classify_check_in(at, rules):
    """-> (shift, work_date, arrival) for a check-in timestamp (naive device time)."""
    clock = at.time()
    if rules.day_start <= clock < rules.night_start:
        return SHIFT_DAY, at.date(), ARRIVAL_ON_TIME if clock <= rules.day_late else ARRIVAL_LATE
    work_date = at.date() if clock >= rules.night_start else at.date() - timedelta(days=1)
    cutoff = datetime.combine(work_date, rules.night_late)
    return SHIFT_NIGHT, work_date, ARRIVAL_ON_TIME if at <= cutoff else ARRIVAL_LATE
