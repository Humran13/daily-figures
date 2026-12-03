"""Seeds tests/browser/spare_parts_edit_delete.spec.js: a Spare Parts super admin
(with explicit section access) and one part with +100 / -20 / +50 history."""
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.extensions import db
from webapp.models.operational_department import SparePartDepartment
from webapp.models.user import ROLE_SUPER_ADMIN, User
from webapp.services import section_access_service
from webapp.services import spare_part_movement_service as msvc
from webapp.services import spare_part_service as psvc

app = create_app()
with app.app_context():
    section_access_service.ensure_seeded()
    user = User.query.filter_by(username="sp-mgr").first()
    if user is None:
        user = User(username="sp-mgr", password_hash=generate_password_hash("BrowserPass123"),
                    role=ROLE_SUPER_ADMIN, active=True)
        db.session.add(user)
        db.session.flush()
    section_access_service.set_sections_for_user(user, ["spare_parts"], user)
    dept = SparePartDepartment(name="Browser Dept", active=True)
    db.session.add(dept)
    part = psvc.create_spare_part(name="Browser Bearing", unit="Boxes")
    db.session.flush()
    msvc.record_stock_in(part, msvc.Decimal("100"), user, business_date="2026-12-01")
    msvc.record_stock_out(part, msvc.Decimal("20"), user, business_date="2026-12-02",
                          requested_by="Sam", department_id=dept.id)
    msvc.record_stock_in(part, msvc.Decimal("50"), user, business_date="2026-12-03")
    db.session.commit()
