"""Seeds tests/browser/security_attendance.spec.js: a Security manager and a
Spare Parts manager (to prove the cross-section lock). No attendance is
imported — the spec drives the real import screen."""
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.extensions import db
from webapp.models.user import ROLE_MANAGER, User
from webapp.services import section_access_service

app = create_app()
with app.app_context():
    section_access_service.ensure_seeded()
    for username, section in (("sec-mgr", "security"), ("sec-sp-mgr", "spare_parts")):
        user = User.query.filter_by(username=username).first()
        if user is None:
            user = User(username=username, password_hash=generate_password_hash("BrowserPass123"),
                        role=ROLE_MANAGER, active=True)
            db.session.add(user)
            db.session.flush()
        section_access_service.set_sections_for_user(user, [section], user)
    db.session.commit()
