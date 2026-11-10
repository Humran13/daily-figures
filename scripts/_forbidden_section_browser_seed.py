"""Seeds the accounts tests/browser/forbidden_section.spec.js needs: a Sales
Person with zero explicit UserSectionAccess rows (proving automatic Sales
access and no automatic access elsewhere), and an ordinary role with exactly
one explicit grant (finished_goods), to confirm that path still lands
correctly and is unaffected by the Sales Person exception.
"""
from werkzeug.security import generate_password_hash

from webapp import create_app
from webapp.extensions import db
from webapp.models.user import ROLE_MANAGER, ROLE_SALESPERSON, User
from webapp.services import section_access_service

app = create_app()
with app.app_context():
    section_access_service.ensure_seeded()

    salesperson = User.query.filter_by(username="fs-salesperson").first()
    if salesperson is None:
        salesperson = User(username="fs-salesperson", password_hash=generate_password_hash("BrowserPass123"),
                           role=ROLE_SALESPERSON, active=True)
        db.session.add(salesperson); db.session.flush()
    # Deliberately NO section_access_service grant for this user at all —
    # the whole point under test is that the role alone is enough for Sales
    # and grants nothing else.

    fg_manager = User.query.filter_by(username="fs-fg-manager").first()
    if fg_manager is None:
        fg_manager = User(username="fs-fg-manager", password_hash=generate_password_hash("BrowserPass123"),
                          role=ROLE_MANAGER, active=True)
        db.session.add(fg_manager); db.session.flush()
    section_access_service.set_sections_for_user(fg_manager, ["finished_goods"], fg_manager)

    db.session.commit()
