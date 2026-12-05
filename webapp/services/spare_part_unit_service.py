"""
Persistent, case-insensitive unit list shared by every spare-part form
(create/edit part -> Stock In/Out movements inherit the part's unit).
"Other" is only a selector choice in the UI, never a stored unit.
"""
from sqlalchemy.exc import IntegrityError

from webapp.extensions import db
from webapp.models.spare_part import SparePart
from webapp.models.spare_part_unit import SparePartUnit

DEFAULT_UNITS = ("pcs", "rolls", "metres", "sets", "litres")
MAX_UNIT_LENGTH = 20
OTHER_SELECTOR = "other"


class SparePartUnitError(ValueError):
    pass


def normalize_unit_name(raw):
    return " ".join(str(raw or "").split())


def ensure_units():
    """Idempotently make sure the defaults and every unit already used by a
    spare part exist in the table (legacy data is preserved, never dropped)."""
    existing = {key for (key,) in db.session.query(SparePartUnit.name_key).all()}
    candidates = list(DEFAULT_UNITS) + [
        u for (u,) in db.session.query(SparePart.unit).distinct().order_by(SparePart.unit).all()
    ]
    added = False
    for raw in candidates:
        name = normalize_unit_name(raw)
        key = name.casefold()
        # The selector label "other" is not a real unit; it is surfaced
        # separately for legacy parts that still carry it.
        if not name or key == OTHER_SELECTOR or key in existing or len(name) > MAX_UNIT_LENGTH:
            continue
        db.session.add(SparePartUnit(name=name, name_key=key))
        existing.add(key)
        added = True
    if added:
        db.session.flush()


def list_units():
    ensure_units()
    return [u.name for u in SparePartUnit.query.order_by(SparePartUnit.id).all()]


def resolve_unit(raw, user=None, *, allow_unchanged=None):
    """
    Return the canonical stored name for `raw`, creating it (inside the
    caller's transaction) when new. Matching is case/whitespace-insensitive,
    so an existing "Boxes" is always reused. `allow_unchanged` lets a
    legacy part keep its current unit value (e.g. "other") untouched.
    """
    name = normalize_unit_name(raw)
    if allow_unchanged is not None and name and name == normalize_unit_name(allow_unchanged):
        return name
    if not name or name.casefold() == OTHER_SELECTOR:
        raise SparePartUnitError("Enter a unit name.")
    if len(name) > MAX_UNIT_LENGTH:
        raise SparePartUnitError(f"Unit name must be {MAX_UNIT_LENGTH} characters or fewer.")
    ensure_units()
    key = name.casefold()
    existing = SparePartUnit.query.filter_by(name_key=key).first()
    if existing is not None:
        return existing.name
    try:
        with db.session.begin_nested():
            db.session.add(SparePartUnit(
                name=name, name_key=key, created_by_user_id=user.id if user else None,
            ))
            db.session.flush()
    except IntegrityError:  # concurrent creator won the race: reuse theirs
        existing = SparePartUnit.query.filter_by(name_key=key).first()
        if existing is None:
            raise
        return existing.name
    return name
