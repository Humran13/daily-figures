"""Seeds tests/browser/security_attendance.spec.js: a Security manager and a
Spare Parts manager (to prove the cross-section lock). No attendance is
imported — the spec drives the real import screen."""
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.extensions import db
from webapp.models.user import ROLE_MANAGER, ROLE_OPERATOR, User
from webapp.services import section_access_service

app = create_app()
with app.app_context():
    section_access_service.ensure_seeded()
    # (username, role, sections): the Operators prove a role name alone gives nothing —
    # only the explicitly granted one may enter Security.
    for username, role, sections in (("sec-mgr", ROLE_MANAGER, ["security"]),
                                     ("sec-sp-mgr", ROLE_MANAGER, ["spare_parts"]),
                                     ("sec-op-granted", ROLE_OPERATOR, ["security"]),
                                     ("sec-op-ungranted", ROLE_OPERATOR, ["finished_goods", "spare_parts"])):
        user = User.query.filter_by(username=username).first()
        if user is None:
            user = User(username=username, password_hash=generate_password_hash("BrowserPass123"),
                        role=role, active=True)
            db.session.add(user)
            db.session.flush()
        section_access_service.set_sections_for_user(user, sections, user)
    db.session.commit()
