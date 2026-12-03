from datetime import datetime, timezone

from webapp.extensions import db


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SparePartUnit(db.Model):
    """
    The one authoritative list of units a spare part may be measured in.
    A spare part carries a unit (SparePart.unit) and every Stock In / Stock
    Out movement snapshots it, so this table feeds every unit dropdown.
    `name_key` is the casefolded name: it is what makes "Boxes", "boxes"
    and " BOXES " the same unit, while `name` keeps the first clean
    spelling for display.
    """
    __tablename__ = "spare_part_units"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20), nullable=False)
    name_key = db.Column(db.String(20), nullable=False, unique=True, index=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    created_at = db.Column(db.DateTime(), nullable=False, default=_utcnow)
