"""
Two-step import: ``analyse()`` previews (read-only); ``commit_import()``
writes everything in ONE transaction (the route owns the commit, a failure
rolls the whole import back). Uploaded files are never kept on disk — only
their SHA-256, size and record counts are recorded for traceability, so
the raw device files (which could sit beside biometric data) are not
retained and no unauthenticated URL can ever serve them.
"""
import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy.exc import IntegrityError

from webapp.extensions import db
from webapp.models.security_attendance import (
    SecurityAttendanceEmployee, SecurityAttendanceImport, SecurityAttendancePunch,
)
from webapp.services.security_attendance import parsers

MAX_FILES = 40
MAX_SHOWN_ERRORS = 50


class AttendanceImportError(ValueError):
    pass


@dataclass
class _Prepared:
    files: list = field(default_factory=list)
    users: dict = field(default_factory=dict)       # user_id -> DeviceUser
    punches: list = field(default_factory=list)     # unique within the upload
    punches_read: int = 0
    in_upload_duplicates: int = 0
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


def _prepare(files):
    """files: list of (filename, bytes). Parses everything; touches no database."""
    prepared = _Prepared()
    if not files:
        prepared.errors.append("Choose at least one file.")
        return prepared
    if len(files) > MAX_FILES:
        prepared.errors.append(f"At most {MAX_FILES} files can be imported at once.")
        return prepared
    seen_identities = set()
    seen_sha = set()
    for filename, data in files:
        if data is None:  # a biometric template: the route never even reads its bytes
            prepared.files.append({"name": filename, "kind": parsers.KIND_TEMPLATE, "sha256": "", "size": 0,
                                   "records": 0, "note": "Biometric template file — not needed for attendance "
                                   "reports. Ignored: its contents are not read, stored or shown."})
            continue
        sha = hashlib.sha256(data).hexdigest()
        kind = parsers.classify_file(filename, data)
        meta = {"name": filename, "kind": kind, "sha256": sha, "size": len(data), "records": 0, "note": ""}
        prepared.files.append(meta)
        if sha in seen_sha:
            meta["note"] = "Same file selected twice in this upload; counted once."
            prepared.warnings.append(f"{filename}: selected twice — the second copy is ignored.")
            continue
        seen_sha.add(sha)
        if kind == parsers.KIND_TEMPLATE:
            meta["note"] = ("Biometric template file — not needed for attendance reports. "
                            "Ignored: its contents are not read, stored or shown.")
            continue
        if kind == parsers.KIND_USERS:
            if len(data) > parsers.MAX_USER_FILE_BYTES:
                prepared.errors.append(f"{filename}: file is too large for an employee file.")
                continue
            result = parsers.parse_user_file(data)
            meta["records"] = len(result.users)
            prepared.errors += [f"{filename}: {e}" for e in result.errors]
            prepared.warnings += [f"{filename}: {w}" for w in result.warnings]
            for user in result.users:
                prepared.users[user.user_id] = user
        elif kind == parsers.KIND_ATTENDANCE:
            if len(data) > parsers.MAX_ATTENDANCE_FILE_BYTES:
                prepared.errors.append(f"{filename}: file is too large for an attendance log.")
                continue
            result = parsers.parse_attendance_file(data)
            meta["records"] = len(result.punches)
            prepared.errors += [f"{filename}: {e}" for e in result.errors]
            prepared.warnings += [f"{filename}: {w}" for w in result.warnings]
            for punch in result.punches:
                prepared.punches_read += 1
                if punch.identity in seen_identities:
                    prepared.in_upload_duplicates += 1
                    continue
                seen_identities.add(punch.identity)
                punch.source_file = filename
                prepared.punches.append(punch)
        else:
            prepared.errors.append(
                f"{filename}: not a recognised employee file or attendance log. "
                "Choose the device's user .dat and attlog .dat files."
            )
    if not prepared.users and not prepared.punches and not prepared.errors:
        prepared.errors.append("No employee file or attendance log was found in the selection.")
    return prepared


def _existing_identities(punches):
    if not punches:
        return set()
    lo = min(p.punched_at for p in punches)
    hi = max(p.punched_at for p in punches)
    rows = db.session.query(
        SecurityAttendancePunch.device_user_id, SecurityAttendancePunch.punched_at,
        SecurityAttendancePunch.status_code, SecurityAttendancePunch.verify_mode,
        SecurityAttendancePunch.field5, SecurityAttendancePunch.field6,
    ).filter(SecurityAttendancePunch.punched_at >= lo, SecurityAttendancePunch.punched_at <= hi).all()
    return {tuple(r) for r in rows}


def _employee_plan(prepared):
    existing = {e.device_user_id: e for e in SecurityAttendanceEmployee.query.all()}
    new_users, changed = [], []
    for user_id, user in prepared.users.items():
        employee = existing.get(user_id)
        if employee is None:
            new_users.append(user)
        elif employee.name_source != "manual" and user.name and employee.name != user.name:
            changed.append((employee, user))
    return existing, new_users, changed


def _summarise(prepared, existing_identities, existing_employees, new_users):
    fresh = [p for p in prepared.punches if p.identity not in existing_identities]
    already = len(prepared.punches) - len(fresh)
    known_ids = set(existing_employees) | set(prepared.users)
    punch_ids = {p.user_id for p in prepared.punches}
    times = [p.punched_at for p in prepared.punches]
    return fresh, {
        "date_from": min(times).date().isoformat() if times else None,
        "date_to": max(times).date().isoformat() if times else None,
        "first_punch_at": min(times).isoformat(sep=" ") if times else None,
        "last_punch_at": max(times).isoformat(sep=" ") if times else None,
        "punches_read": prepared.punches_read,
        "punches_new": len(fresh),
        "duplicates_skipped": prepared.in_upload_duplicates + already,
        "employees_in_file": len(prepared.users),
        "employees_new": len(new_users),
        "ids_with_punches": len(punch_ids),
        "known_ids": len(punch_ids & known_ids),
        "unmatched_ids": sorted(punch_ids - known_ids, key=lambda x: (len(x), x)),
    }


def analyse(files):
    prepared = _prepare(files)
    existing_identities = _existing_identities(prepared.punches)
    employees, new_users, changed = _employee_plan(prepared)
    fresh, summary = _summarise(prepared, existing_identities, employees, new_users)
    imported_shas = set()
    for batch in SecurityAttendanceImport.query.all():
        imported_shas |= {f.get("sha256") for f in json.loads(batch.files_json or "[]")}
    for meta in prepared.files:
        meta["previously_imported"] = meta["sha256"] in imported_shas and meta["kind"] != parsers.KIND_TEMPLATE
    warnings = list(prepared.warnings)
    for meta in prepared.files:
        if meta["previously_imported"]:
            warnings.append(f"{meta['name']}: this exact file was imported before; its punches will be skipped as duplicates.")
    summary.update({
        "files": prepared.files,
        "employees_renamed": len(changed),
        "errors": prepared.errors[:MAX_SHOWN_ERRORS],
        "error_count": len(prepared.errors),
        "warnings": warnings[:MAX_SHOWN_ERRORS],
        "can_import": not prepared.errors and (bool(prepared.users) or bool(prepared.punches)),
    })
    return summary


def commit_import(files, user):
    """Atomic: raises AttendanceImportError (caller rolls back) on any problem."""
    prepared = _prepare(files)
    if prepared.errors:
        raise AttendanceImportError("Import blocked: " + "; ".join(prepared.errors[:5]))
    existing_identities = _existing_identities(prepared.punches)
    employees, new_users, changed = _employee_plan(prepared)
    fresh, summary = _summarise(prepared, existing_identities, employees, new_users)
    if not prepared.users and not prepared.punches:
        raise AttendanceImportError("Nothing to import.")

    for u in new_users:
        db.session.add(SecurityAttendanceEmployee(
            device_user_id=u.user_id, name=u.name or f"User {u.user_id}", name_source="device",
        ))
    for employee, u in changed:
        employee.name = u.name
    batch = SecurityAttendanceImport(
        uploaded_by_user_id=user.id if user else None, uploaded_by=user.username if user else None,
        files_json=json.dumps([{k: m[k] for k in ("name", "kind", "sha256", "size", "records")}
                               for m in prepared.files]),
        first_punch_at=min((p.punched_at for p in prepared.punches), default=None),
        last_punch_at=max((p.punched_at for p in prepared.punches), default=None),
        punches_read=summary["punches_read"], punches_imported=len(fresh),
        duplicates_skipped=summary["duplicates_skipped"],
        employees_added=len(new_users), employees_updated=len(changed),
        unmatched_ids_json=json.dumps(summary["unmatched_ids"]),
        warnings_json=json.dumps(prepared.warnings[:MAX_SHOWN_ERRORS]),
    )
    db.session.add(batch)
    db.session.flush()
    if fresh:
        try:
            with db.session.begin_nested():
                db.session.bulk_insert_mappings(SecurityAttendancePunch, [{
                    "import_id": batch.id, "device_user_id": p.user_id, "punched_at": p.punched_at,
                    "status_code": p.status, "verify_mode": p.verify_mode, "field5": p.field5,
                    "field6": p.field6, "source_file": getattr(p, "source_file", None),
                    "source_line": p.line_no, "raw_line": p.raw_line[:200],
                } for p in fresh])
        except IntegrityError:
            raise AttendanceImportError(
                "Another import added some of these punches at the same time. Nothing was imported; please retry."
            ) from None
    return batch
