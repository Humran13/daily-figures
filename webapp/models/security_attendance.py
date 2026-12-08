"""
Security → attendance data. Raw punches are the source of truth; every
report is derived from them on demand (nothing here stores monthly totals).
Biometric template data is deliberately never stored.
"""
import json
from datetime import datetime, timezone

from webapp.extensions import db


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SecurityAttendanceEmployee(db.Model):
    """A device user. `device_user_id` is the stable key the punch log uses."""
    __tablename__ = "security_attendance_employees"

    id = db.Column(db.Integer, primary_key=True)
    device_user_id = db.Column(db.String(24), nullable=False, unique=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    # 'device' = from a user file (a later user file may rename);
    # 'manual' = set by an authorised person (never overwritten by an import).
    name_source = db.Column(db.String(10), nullable=False, default="device")
    created_at = db.Column(db.DateTime(), nullable=False, default=_utcnow)
    updated_at = db.Column(db.DateTime(), nullable=False, default=_utcnow, onupdate=_utcnow)

    def to_dict(self):
        return {"id": self.id, "user_id": self.device_user_id, "name": self.name, "name_source": self.name_source}


class SecurityAttendanceImport(db.Model):
    __tablename__ = "security_attendance_imports"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime(), nullable=False, default=_utcnow, index=True)
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    uploaded_by = db.Column(db.String(80), nullable=True)
    # JSON list: [{"name", "kind", "sha256", "size", "records"}]
    files_json = db.Column(db.Text, nullable=False, default="[]")
    first_punch_at = db.Column(db.DateTime(), nullable=True)
    last_punch_at = db.Column(db.DateTime(), nullable=True)
    punches_read = db.Column(db.Integer, nullable=False, default=0)
    punches_imported = db.Column(db.Integer, nullable=False, default=0)
    duplicates_skipped = db.Column(db.Integer, nullable=False, default=0)
    employees_added = db.Column(db.Integer, nullable=False, default=0)
    employees_updated = db.Column(db.Integer, nullable=False, default=0)
    unmatched_ids_json = db.Column(db.Text, nullable=False, default="[]")
    warnings_json = db.Column(db.Text, nullable=False, default="[]")

    def to_dict(self):
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "uploaded_by": self.uploaded_by,
            "files": json.loads(self.files_json or "[]"),
            "first_punch_at": self.first_punch_at.isoformat(sep=" ") if self.first_punch_at else None,
            "last_punch_at": self.last_punch_at.isoformat(sep=" ") if self.last_punch_at else None,
            "punches_read": self.punches_read,
            "punches_imported": self.punches_imported,
            "duplicates_skipped": self.duplicates_skipped,
            "employees_added": self.employees_added,
            "employees_updated": self.employees_updated,
            "unmatched_ids": json.loads(self.unmatched_ids_json or "[]"),
            "warnings": json.loads(self.warnings_json or "[]"),
        }


class SecurityAttendancePunch(db.Model):
    __tablename__ = "security_attendance_punches"

    id = db.Column(db.Integer, primary_key=True)
    import_id = db.Column(db.Integer, db.ForeignKey("security_attendance_imports.id"), nullable=False, index=True)
    device_user_id = db.Column(db.String(24), nullable=False)
    # Naive device-local time (Africa/Kampala). Never converted, so a 07:35:24
    # punch is always reported as 07:35:24.
    punched_at = db.Column(db.DateTime(), nullable=False)
    status_code = db.Column(db.Integer, nullable=False)  # 0 check-in, 1 check-out, else unsupported
    verify_mode = db.Column(db.Integer, nullable=False)
    field5 = db.Column(db.Integer, nullable=False)
    field6 = db.Column(db.Integer, nullable=False)
    source_file = db.Column(db.String(255), nullable=True)
    source_line = db.Column(db.Integer, nullable=True)
    raw_line = db.Column(db.String(200), nullable=True)

    __table_args__ = (
        # An identical punch can exist once, no matter how many times its file is uploaded.
        db.UniqueConstraint(
            "device_user_id", "punched_at", "status_code", "verify_mode", "field5", "field6",
            name="uq_security_punch_identity",
        ),
        db.Index("ix_security_punch_user_time", "device_user_id", "punched_at"),
        db.Index("ix_security_punch_time", "punched_at"),
    )


class SecurityAttendanceSettings(db.Model):
    """
    The shift/lateness boundaries used to INTERPRET raw punches (single row,
    id = 1; absent row == built-in defaults, so existing installations behave
    correctly with no data step). Changing them never touches a punch.
    """
    __tablename__ = "security_attendance_settings"

    id = db.Column(db.Integer, primary_key=True)
    day_start = db.Column(db.Time(), nullable=False)
    day_late = db.Column(db.Time(), nullable=False)
    night_start = db.Column(db.Time(), nullable=False)
    night_late = db.Column(db.Time(), nullable=False)
    updated_at = db.Column(db.DateTime(), nullable=False, default=_utcnow, onupdate=_utcnow)
    updated_by = db.Column(db.String(80), nullable=True)
