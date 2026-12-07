"""Seeds tests/browser/spare_parts_stock_report.spec.js: a Spare Parts manager and six
parts across two categories (2 low, 2 no stock, 2 healthy)."""
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.extensions import db
from webapp.models.spare_part_category import SparePartCategory
from webapp.models.user import ROLE_MANAGER, User
from webapp.services import section_access_service
from webapp.services import spare_part_movement_service as msvc
from webapp.services import spare_part_service as psvc

app = create_app()
with app.app_context():
    section_access_service.ensure_seeded()
    user = User.query.filter_by(username="sr-mgr").first()
    if user is None:
        user = User(username="sr-mgr", password_hash=generate_password_hash("BrowserPass123"),
                    role=ROLE_MANAGER, active=True)
        db.session.add(user)
        db.session.flush()
    section_access_service.set_sections_for_user(user, ["spare_parts"], user)
    # The migrated scratch DB already holds the catalogue; park it so counts are deterministic.
    from webapp.models.spare_part import SparePart
    SparePart.query.update({SparePart.active: False})
    mech, elec = SparePartCategory(name="Mechanical", active=True), SparePartCategory(name="Electrical", active=True)
    db.session.add_all([mech, elec])
    db.session.flush()
    from decimal import Decimal
    for name, cat, minimum, stock in (
        ("Bearing Alpha", mech, 10, 5), ("Bearing Beta", mech, 10, 0), ("Relay Gamma", elec, 5, 0),
        ("Fuse Delta", elec, 5, 3), ("Belt Epsilon", mech, 5, 50), ("Cable Zeta", elec, None, 2),
    ):
        part = psvc.create_spare_part(name=name, unit="pcs", category_id=cat.id,
                                      minimum_stock=Decimal(minimum) if minimum is not None else None)
        db.session.flush()
        if stock:
            msvc.record_stock_in(part, Decimal(stock), user, business_date="2026-12-01")
    db.session.commit()
