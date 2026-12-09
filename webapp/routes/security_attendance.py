from flask import Blueprint, Response, jsonify, request
from sqlalchemy import func

from webapp.auth import current_user, login_required
from webapp.extensions import db
from webapp.models.section import SECTION_SECURITY
from webapp.models.security_attendance import (
    SecurityAttendanceEmployee, SecurityAttendanceImport, SecurityAttendancePunch,
)
from webapp.services import section_access_service
from webapp.services.audit_service import record_audit
from webapp.services.security_attendance import import_service, parsers, report_service, settings_service

# Access model: the Security section's own authorization is the ONLY gate.
# Every route needs (1) a session logged into the Security section (the
# blueprint -> section gate in webapp/__init__.py) AND (2) a live
# authorization re-check below: Super Admin (global section access) or an
# explicit Security grant. A role name alone (manager, accountant, operator,
# sales person, viewer, ...) never confers Security access, and a grant that
# is revoked mid-session takes effect on the very next request. A user who is
# authorized for Security may import, map, view, report and export.
MAX_REQUEST_BYTES = 60 * 1024 * 1024

security_attendance_bp = Blueprint("security_attendance", __name__, url_prefix="/api/security/attendance")


@security_attendance_bp.before_request
def _require_security_authorization():
    user = current_user()
    if user is None:
        return None  # each route's @login_required answers 401
    if not section_access_service.user_has_section_code(user, SECTION_SECURITY):
        return jsonify({"error": "forbidden_section"}), 403
    return None


def _uploaded_files():
    files = []
    for storage in request.files.getlist("files"):
        name = (storage.filename or "").strip()
        if not name:
            continue
        name = name.replace("\\", "/").split("/")[-1][:200]
        if parsers.classify_file(name, b"") == parsers.KIND_TEMPLATE:
            files.append((name, None))  # never read
            continue
        files.append((name, storage.stream.read(parsers.MAX_ATTENDANCE_FILE_BYTES + 1)))
    return files


def _too_big():
    return request.content_length is not None and request.content_length > MAX_REQUEST_BYTES


@security_attendance_bp.route("/analyse", methods=["POST"])
@login_required
def analyse():
    if _too_big():
        return jsonify({"error": "The upload is too large."}), 413
    return jsonify(import_service.analyse(_uploaded_files()))


@security_attendance_bp.route("/import", methods=["POST"])
@login_required
def import_attendance():
    if _too_big():
        return jsonify({"error": "The upload is too large."}), 413
    try:
        batch = import_service.commit_import(_uploaded_files(), current_user())
        record_audit(current_user(), "security_attendance_import", "security_attendance_import",
                     entity_id=batch.id, after={k: v for k, v in batch.to_dict().items() if k != "warnings"})
        db.session.commit()
    except import_service.AttendanceImportError as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 400
    except Exception:
        db.session.rollback()
        raise
    return jsonify(batch.to_dict()), 201


@security_attendance_bp.route("/imports", methods=["GET"])
@login_required
def imports():
    rows = SecurityAttendanceImport.query.order_by(SecurityAttendanceImport.id.desc()).limit(200).all()
    return jsonify([r.to_dict() for r in rows])


def _punch_stats():
    rows = db.session.query(
        SecurityAttendancePunch.device_user_id, func.count(SecurityAttendancePunch.id),
        func.min(SecurityAttendancePunch.punched_at), func.max(SecurityAttendancePunch.punched_at),
    ).group_by(SecurityAttendancePunch.device_user_id).all()
    return {uid: (n, lo, hi) for uid, n, lo, hi in rows}


@security_attendance_bp.route("/employees", methods=["GET"])
@login_required
def employees():
    stats = _punch_stats()
    needle = (request.args.get("q") or "").strip().casefold()
    people = report_service.list_employees(stats.keys())
    out = []
    for p in people:
        n, lo, hi = stats.get(p["user_id"], (0, None, None))
        if needle and needle not in p["name"].casefold() and needle not in p["user_id"].casefold():
            continue
        out.append({**p, "punches": n, "first_date": lo.date().isoformat() if lo else None,
                    "last_date": hi.date().isoformat() if hi else None})
    return jsonify({"employees": out, "unmatched": [e for e in out if not e["matched"]]})


@security_attendance_bp.route("/employees", methods=["POST"])
@login_required
def map_employee():
    """Resolve an unmatched ID (or correct a name): creates/renames the employee for a device ID."""
    d = request.get_json(silent=True) or {}
    user_id = str(d.get("user_id") or "").strip()
    name = " ".join(str(d.get("name") or "").split())
    if not user_id or not parsers._USER_ID_RE.match(user_id):
        return jsonify({"error": "Enter a valid User ID."}), 400
    if not name or len(name) > 120:
        return jsonify({"error": "Enter the employee's name (up to 120 characters)."}), 400
    employee = SecurityAttendanceEmployee.query.filter_by(device_user_id=user_id).first()
    before = employee.to_dict() if employee else None
    if employee is None:
        employee = SecurityAttendanceEmployee(device_user_id=user_id, name=name, name_source="manual")
        db.session.add(employee)
    else:
        employee.name, employee.name_source = name, "manual"
    db.session.flush()
    record_audit(current_user(), "security_attendance_map_employee", "security_attendance_employee",
                 entity_id=user_id, before=before, after=employee.to_dict())
    db.session.commit()
    return jsonify(employee.to_dict()), 200 if before else 201


@security_attendance_bp.route("/months", methods=["GET"])
@login_required
def months():
    rows = db.session.query(func.strftime("%Y-%m", SecurityAttendancePunch.punched_at)).distinct().all()
    return jsonify(sorted((r[0] for r in rows), reverse=True))


@security_attendance_bp.route("/summary", methods=["GET"])
@login_required
def summary():
    first, last = report_service._coverage()
    stats = _punch_stats()
    employee_ids = {e.device_user_id for e in SecurityAttendanceEmployee.query.all()}
    return jsonify({
        "employees": len(employee_ids), "punches": sum(v[0] for v in stats.values()),
        "unmatched_ids": len(set(stats) - employee_ids),
        "imports": SecurityAttendanceImport.query.count(),
        "first_punch_at": first.isoformat(sep=" ") if first else None,
        "last_punch_at": last.isoformat(sep=" ") if last else None,
    })


@security_attendance_bp.route("/settings", methods=["GET"])
@login_required
def get_settings():
    return jsonify(settings_service.get_rules().to_dict())


@security_attendance_bp.route("/settings", methods=["PUT"])
@login_required
def put_settings():
    """Server-authoritative: the shift/arrival of any punch is always computed from these saved rules."""
    try:
        before, after = settings_service.save_rules(request.get_json(silent=True), current_user())
        record_audit(current_user(), "security_attendance_settings", "security_attendance_settings",
                     entity_id=1, before=before, after=after)
        db.session.commit()
    except settings_service.SettingsError as e:
        db.session.rollback()
        return jsonify({"error": e.errors[0], "errors": e.errors}), 400
    except Exception:
        db.session.rollback()
        raise
    return jsonify(after)


def _period_args():
    return {k: (request.args.get(k) or None) for k in ("month", "date_from", "date_to")}


def _reports(include_search=False):
    return report_service.build_reports(
        user_id=request.args.get("user_id") or None,
        search=request.args.get("q") if include_search else None,
        shift=request.args.get("shift"), sort=request.args.get("sort"), **_period_args(),
    )


@security_attendance_bp.route("/overview", methods=["GET"])
@login_required
def overview():
    try:
        reports = _reports(include_search=True)
    except (report_service.ReportPeriodError, report_service.ReportOptionError) as e:
        return jsonify({"error": str(e)}), 400
    shift = report_service.normalise_shift(request.args.get("shift"))
    first = reports[0]["period"] if reports else None
    start, end, title = report_service.resolve_period(**_period_args())
    return jsonify({
        "period": first or {"title": title, "start": start.isoformat(), "end": end.isoformat(), "range_label": ""},
        "rows": [report_service.overview_row(r) for r in reports],
        "shift_filter": {"value": shift, "label": report_service.SHIFT_LABELS[shift]},
    })


@security_attendance_bp.route("/report", methods=["GET"])
@login_required
def report():
    try:
        reports = _reports()
    except (report_service.ReportPeriodError, report_service.ReportOptionError) as e:
        return jsonify({"error": str(e)}), 400
    if request.args.get("user_id") and not reports:
        return jsonify({"error": "Employee not found."}), 404
    return jsonify({"reports": reports})


_EXPORTS = {
    "pdf": ("application/pdf", "pdf"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "docx"),
}


@security_attendance_bp.route("/report.<fmt>", methods=["GET"])
@login_required
def export(fmt):
    if fmt not in _EXPORTS:
        return jsonify({"error": "unsupported format"}), 400
    try:
        reports = _reports()
    except (report_service.ReportPeriodError, report_service.ReportOptionError) as e:
        return jsonify({"error": str(e)}), 400
    if request.args.get("user_id") and not reports:
        return jsonify({"error": "Employee not found."}), 404
    if fmt == "pdf":
        from webapp.services.security_attendance.render_pdf import render_pdf
        content = render_pdf(reports)
    elif fmt == "xlsx":
        from webapp.services.security_attendance.render_xlsx import render_xlsx
        content = render_xlsx(reports)
    else:
        try:
            from webapp.services.security_attendance.render_docx import render_docx
        except ImportError:
            return jsonify({"error": "Word export is not available on this server."}), 501
        try:
            content = render_docx(reports)
        except ImportError:
            return jsonify({"error": "Word export is not available on this server."}), 501
    scope = reports[0]["employee"]["name"] if len(reports) == 1 else "All employees"
    period = reports[0]["period"]["title"] if reports else "report"
    filename = "".join(c if c.isalnum() or c in " -_" else "" for c in f"Attendance {scope} {period}").strip().replace(" ", "_")
    record_audit(current_user(), "security_attendance_export", "security_attendance",
                 after={"format": fmt, "scope": scope, "period": period, "employees": len(reports)})
    db.session.commit()
    return Response(content, mimetype=_EXPORTS[fmt][0], headers={
        "Content-Disposition": f"attachment; filename={filename}.{_EXPORTS[fmt][1]}",
        "Cache-Control": "no-store",
    })
