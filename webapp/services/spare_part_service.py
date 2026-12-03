"""
Spare Part / Machine / Supplier master-data CRUD. Deactivate-only, no hard
delete — mirrors webapp/routes/admin_products.py's pattern exactly, since
a SparePart/Machine/Supplier referenced by any movement/association must
never disappear out from under historical data.
"""
import re
from decimal import Decimal

from sqlalchemy import or_

from webapp.extensions import db
from webapp.models.audit_log import AuditLog
from webapp.models.machine import Machine, MachineAlias
from webapp.models.operational_department import SparePartDepartment
from webapp.models.spare_part import (
    COST_SOURCE_CHINA, COST_SOURCE_LOCAL, COST_SOURCES, SparePart,
    SparePartMachine, SparePartSupplier, current_cost,
    profit_and_margin,
)
from webapp.models.spare_part_category import SparePartCategory
from webapp.models.spare_part_import_row import SparePartImportRow
from webapp.models.spare_part_movement import SparePartMovement
from webapp.models.supplier import Supplier
from webapp.services.audit_service import record_audit

PRICE_CHANGE_ACTION = "price_change"


class SparePartError(ValueError):
    pass


def normalize_text(value):
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).strip())


def normalize_key(value):
    return normalize_text(value).casefold()


def rank_suggestions(display_values, query, limit=10):
    """
    Ranks a set of already-deduplicated display strings against a typed
    query for an autocomplete "memory" field (spare-part Name, Stock Count
    Reason): exact match, then starts-with, then any word starting with it,
    then plain substring — all case/whitespace-insensitive. Ties break by
    shorter value, then alphabetically, so a concise close match sorts
    ahead of a long one that merely also qualifies.
    """
    q = normalize_key(query)
    if not q:
        return []
    scored = []
    for value in display_values:
        key = normalize_key(value)
        if key == q:
            score = 0
        elif key.startswith(q):
            score = 1
        elif re.search(r"\b" + re.escape(q), key):
            score = 2
        elif q in key:
            score = 3
        else:
            continue
        scored.append((score, len(value), value.casefold(), value))
    scored.sort(key=lambda t: t[:3])
    return [item[3] for item in scored[:limit]]


# Whole-cell, case-insensitive exact matches only — never a substring
# replacement, so a real multi-word product name (e.g. "Bearings Hajj",
# "Grooved Bearings") is never mangled. Scoped to the import pipeline
# only (see spare_part_import_service.py); manual admin entry is
# untouched. "Linear Brg" gets its own canonical name since a linear
# bearing is a genuinely different physical item from a rotary one.
GENERIC_NAME_ALIASES = {
    "br": "Bearing", "b.r.": "Bearing", "b.r": "Bearing",
    "brg": "Bearing", "bearing": "Bearing", "bearings": "Bearing",
    "linear brg": "Linear Bearing", "linear bearing": "Linear Bearing", "linear bearings": "Linear Bearing",
}


def clean_spare_name(raw_name):
    """Trims/collapses whitespace, then maps a known generic abbreviation
    to its canonical name. Never guesses at spelling beyond this exact,
    pre-approved alias set — anything else is returned normalized as-is."""
    text = normalize_text(raw_name)
    if not text:
        return text
    return GENERIC_NAME_ALIASES.get(text.casefold(), text)


def normalize_machine(raw_text, actor=None):
    """
    Finds-or-creates the canonical Machine for a raw machine string,
    normalizing only whitespace/case — never spelling. A value containing
    "/" or other separators (e.g. "np/tp") is kept as ONE literal alias
    rather than being split, since which machines it actually refers to
    can't be established automatically (see MachineAlias docstring).
    Returns None for a blank/missing raw_text.
    """
    raw = normalize_text(raw_text)
    if not raw:
        return None
    norm = raw.casefold()
    alias = MachineAlias.query.filter_by(normalized_text=norm).first()
    if alias is not None:
        return db.session.get(Machine, alias.machine_id)

    code = unique_machine_code(raw)
    machine = Machine(code=code, name=raw, active=True)
    db.session.add(machine)
    db.session.flush()
    db.session.add(MachineAlias(machine_id=machine.id, raw_text=raw, normalized_text=norm))
    db.session.flush()
    return machine


def is_ambiguous_machine_text(raw_text):
    raw = normalize_text(raw_text)
    return bool(re.search(r"[/,&]", raw))


def unique_machine_code(raw_text):
    base = re.sub(r"[^a-z0-9]+", "_", raw_text.casefold()).strip("_") or "machine"
    candidate = base
    n = 2
    while Machine.query.filter_by(code=candidate).first() is not None:
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def find_or_create_supplier(name, building=None, contacts=None, notes=None):
    name = normalize_text(name)
    if not name:
        return None
    building_norm = normalize_key(building)
    candidates = Supplier.query.filter(db.func.lower(Supplier.name) == name.casefold()).all()
    for s in candidates:
        if normalize_key(s.building) == building_norm:
            return s
    supplier = Supplier(name=name, building=normalize_text(building) or None,
                         contacts=normalize_text(contacts) or None, notes=notes, active=True)
    db.session.add(supplier)
    db.session.flush()
    return supplier


def _assign_code(spare_part):
    spare_part.code = f"SP-{spare_part.id:05d}"


def combine_specifications(model, size):
    """
    Conservative Model+Size -> Specifications join — the single rule
    shared by the importer and the one-time migration backfill, so the
    two can never disagree: "{model} - {size}" if both are set, whichever
    one is set alone, else None. Never invents text beyond what's given.
    """
    model = normalize_text(model)
    size = normalize_text(size)
    if model and size:
        return f"{model} - {size}"
    return model or size or None


def find_probable_duplicate(name, specifications=None, category_id=None, exclude_id=None):
    """
    Conservative duplicate detector for the "add spare" warning — never
    auto-merges, just flags a probable match for a human to confirm or
    dismiss. Matches on normalized (name, specifications); category is an
    extra signal when both records have one, not a requirement (an
    uncategorized legacy record can still be flagged against a new
    categorized one with the same name/specs).
    """
    name_key = normalize_key(name)
    specs_key = normalize_key(specifications)
    if not name_key:
        return None
    query = SparePart.query.filter(db.func.lower(SparePart.name) == name_key)
    if exclude_id:
        query = query.filter(SparePart.id != exclude_id)
    for candidate in query.all():
        if normalize_key(candidate.specifications) != specs_key:
            continue
        if category_id and candidate.category_id and candidate.category_id != category_id:
            continue
        return candidate
    return None


def create_spare_part(*, name, model=None, size=None, specifications=None, category_id=None,
                       unit="pcs", minimum_stock=None, buying_price=None,
                       china_buying_price=None, local_buying_price=None,
                       preferred_cost_source=None, selling_price=None,
                       location=None, notes=None, machine_ids=None,
                       critical=False, critical_note=None, safety_stock_override=None, user=None):
    name = normalize_text(name)
    if not name:
        raise SparePartError("name is required")
    unit = _resolve_unit(unit or "pcs", user)
    if category_id is not None and db.session.get(SparePartCategory, category_id) is None:
        raise SparePartError(f"unknown category id {category_id}")

    specs = normalize_text(specifications) or combine_specifications(model, size)
    spare_part = SparePart(
        name=name, model=normalize_text(model) or None, size=normalize_text(size) or None,
        specifications=specs, category_id=category_id,
        unit=unit or "pcs", minimum_stock=minimum_stock, buying_price=buying_price,
        china_buying_price=china_buying_price, local_buying_price=local_buying_price,
        preferred_cost_source=preferred_cost_source, selling_price=selling_price,
        location=normalize_text(location) or None,
        notes=notes, active=True, current_stock_cache=0,
        critical=bool(critical), critical_note=normalize_text(critical_note) or None,
        safety_stock_override=safety_stock_override,
    )
    db.session.add(spare_part)
    validate_pricing(spare_part)
    db.session.flush()
    _assign_code(spare_part)

    for machine_id in (machine_ids or []):
        if db.session.get(Machine, machine_id) is None:
            raise SparePartError(f"unknown machine id {machine_id}")
        db.session.add(SparePartMachine(spare_part_id=spare_part.id, machine_id=machine_id))
    db.session.flush()
    return spare_part


def _resolve_unit(raw, user=None, allow_unchanged=None):
    from webapp.services.spare_part_unit_service import SparePartUnitError, resolve_unit
    try:
        return resolve_unit(raw, user, allow_unchanged=allow_unchanged)
    except SparePartUnitError as e:
        raise SparePartError(str(e)) from None


def update_spare_part(spare_part, changes, machine_ids=None, user=None):
    if "name" in changes:
        name = normalize_text(changes["name"])
        if not name:
            raise SparePartError("name cannot be empty")
        spare_part.name = name
    if "model" in changes:
        spare_part.model = normalize_text(changes["model"]) or None
    if "size" in changes:
        spare_part.size = normalize_text(changes["size"]) or None
    if "specifications" in changes:
        spare_part.specifications = normalize_text(changes["specifications"]) or None
    if "category_id" in changes:
        category_id = changes["category_id"]
        if category_id is not None and db.session.get(SparePartCategory, category_id) is None:
            raise SparePartError(f"unknown category id {category_id}")
        spare_part.category_id = category_id
    if "unit" in changes:
        spare_part.unit = _resolve_unit(changes["unit"], user, allow_unchanged=spare_part.unit)
    if "minimum_stock" in changes:
        spare_part.minimum_stock = changes["minimum_stock"]
    if "safety_stock_override" in changes:
        spare_part.safety_stock_override = changes["safety_stock_override"]
    if "buying_price" in changes:
        # Backward-compatible API: once a source is selected, an old client
        # editing buying_price edits that selected source rather than a hidden
        # legacy fallback.
        if spare_part.preferred_cost_source == COST_SOURCE_CHINA:
            spare_part.china_buying_price = changes["buying_price"]
        elif spare_part.preferred_cost_source == COST_SOURCE_LOCAL:
            spare_part.local_buying_price = changes["buying_price"]
        else:
            spare_part.buying_price = changes["buying_price"]
    if "china_buying_price" in changes:
        spare_part.china_buying_price = changes["china_buying_price"]
    if "local_buying_price" in changes:
        spare_part.local_buying_price = changes["local_buying_price"]
    if "preferred_cost_source" in changes:
        spare_part.preferred_cost_source = changes["preferred_cost_source"]
    if "selling_price" in changes:
        spare_part.selling_price = changes["selling_price"]
    if "location" in changes:
        spare_part.location = normalize_text(changes["location"]) or None
    if "notes" in changes:
        spare_part.notes = changes["notes"]
    if "active" in changes:
        spare_part.active = bool(changes["active"])
    if "critical" in changes:
        spare_part.critical = bool(changes["critical"])
    if "critical_note" in changes:
        spare_part.critical_note = normalize_text(changes["critical_note"]) or None

    validate_pricing(spare_part)

    if machine_ids is not None:
        for m_id in machine_ids:
            if db.session.get(Machine, m_id) is None:
                raise SparePartError(f"unknown machine id {m_id}")
        existing = {sm.machine_id: sm for sm in SparePartMachine.query.filter_by(spare_part_id=spare_part.id).all()}
        target = set(machine_ids)
        for m_id in target - set(existing):
            db.session.add(SparePartMachine(spare_part_id=spare_part.id, machine_id=m_id))
        for m_id, row in existing.items():
            if m_id not in target:
                db.session.delete(row)
    db.session.flush()
    return spare_part


def spare_part_machines(spare_part_id):
    return (
        db.session.query(Machine)
        .join(SparePartMachine, SparePartMachine.machine_id == Machine.id)
        .filter(SparePartMachine.spare_part_id == spare_part_id)
        .order_by(Machine.name)
        .all()
    )


def spare_part_suppliers(spare_part_id):
    return SparePartSupplier.query.filter_by(spare_part_id=spare_part_id).order_by(SparePartSupplier.id).all()


# ---------- categories / operational departments ----------
# Same deactivate-only philosophy as Machine/Supplier above — these are
# small, elevated-managed lookup tables, never hard-deleted once in use.

def create_category(name):
    name = normalize_text(name)
    if not name:
        raise SparePartError("name is required")
    if SparePartCategory.query.filter(db.func.lower(SparePartCategory.name) == name.casefold()).first():
        raise SparePartError("a category with this name already exists")
    category = SparePartCategory(name=name, active=True)
    db.session.add(category)
    db.session.flush()
    return category


def update_category(category, changes):
    if "name" in changes:
        name = normalize_text(changes["name"])
        if not name:
            raise SparePartError("name cannot be empty")
        clash = SparePartCategory.query.filter(
            db.func.lower(SparePartCategory.name) == name.casefold(), SparePartCategory.id != category.id,
        ).first()
        if clash:
            raise SparePartError("a category with this name already exists")
        category.name = name
    if "active" in changes:
        category.active = bool(changes["active"])
    db.session.flush()
    return category


def create_department(name):
    name = normalize_text(name)
    if not name:
        raise SparePartError("name is required")
    if SparePartDepartment.query.filter(db.func.lower(SparePartDepartment.name) == name.casefold()).first():
        raise SparePartError("a department with this name already exists")
    department = SparePartDepartment(name=name, active=True)
    db.session.add(department)
    db.session.flush()
    return department


def update_department(department, changes):
    if "name" in changes:
        name = normalize_text(changes["name"])
        if not name:
            raise SparePartError("name cannot be empty")
        clash = SparePartDepartment.query.filter(
            db.func.lower(SparePartDepartment.name) == name.casefold(), SparePartDepartment.id != department.id,
        ).first()
        if clash:
            raise SparePartError("a department with this name already exists")
        department.name = name
    if "active" in changes:
        department.active = bool(changes["active"])
    db.session.flush()
    return department


# ---------- shared search (every spare-part picker/list goes through this) ----------

def _escape_like(token):
    return token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_spare_parts(query=None, *, include_inactive=False, category_id=None):
    """
    The ONE spare-part search implementation. Stock In/Out, Adjustments,
    Master Data, History filters and Admin Pricing all reach it through
    GET /api/spare-parts?q=. Whitespace-separated tokens are ANDed; each
    token must appear (case-insensitive, substring) in at least one of:
    name, specifications, model, size, code, or a linked machine's name.
    So "Bearing" and "22213" each locate the same bearing, and
    "bearing 22213" narrows to it.
    """
    query_obj = SparePart.query
    if not include_inactive:
        query_obj = query_obj.filter(SparePart.active.is_(True))
    if category_id is not None:
        query_obj = query_obj.filter(SparePart.category_id == category_id)

    for token in normalize_text(query).split():
        pattern = f"%{_escape_like(token)}%"
        machine_match = (
            db.session.query(SparePartMachine.id)
            .join(Machine, Machine.id == SparePartMachine.machine_id)
            .filter(SparePartMachine.spare_part_id == SparePart.id, Machine.name.ilike(pattern, escape="\\"))
            .exists()
        )
        query_obj = query_obj.filter(or_(
            SparePart.name.ilike(pattern, escape="\\"),
            SparePart.specifications.ilike(pattern, escape="\\"),
            SparePart.model.ilike(pattern, escape="\\"),
            SparePart.size.ilike(pattern, escape="\\"),
            SparePart.code.ilike(pattern, escape="\\"),
            machine_match,
        ))
    return query_obj.order_by(SparePart.name, SparePart.specifications, SparePart.id).all()


# ---------- financial figures (Super Admin only; see admin_spare_pricing routes) ----------

def _usable_price(value):
    return value is not None and value > 0


def validate_pricing(spare_part):
    for field in ("buying_price", "china_buying_price", "local_buying_price", "selling_price"):
        value = getattr(spare_part, field)
        if value is not None and value < 0:
            raise SparePartError(f"{field} cannot be negative")
    source = spare_part.preferred_cost_source
    if source is not None and source not in COST_SOURCES:
        raise SparePartError("Preferred Cost Source must be China or Local")
    if source == COST_SOURCE_CHINA and not _usable_price(spare_part.china_buying_price):
        raise SparePartError("China Buying Price must be greater than zero before China can be the preferred source")
    if source == COST_SOURCE_LOCAL and not _usable_price(spare_part.local_buying_price):
        raise SparePartError("Local Buying Price must be greater than zero before Local can be the preferred source")


def pricing_snapshot(spare_part):
    return {
        "china_buying_price": spare_part.china_buying_price,
        "local_buying_price": spare_part.local_buying_price,
        "selling_price": spare_part.selling_price,
        "preferred_cost_source": spare_part.preferred_cost_source,
        # Kept only so changes through legacy API clients remain audited.
        "buying_price": spare_part.buying_price,
    }


def pricing_summary(spare_part, stock):
    """
    Pricing & Profit figures for one spare part at a given stock quantity
    (Decimal). Amounts are quantised to 2dp. Any figure that needs a
    missing price is None rather than guessed. Margin follows
    profit_and_margin()'s convention (Profit / Selling * 100).
    """
    buying = current_cost(spare_part)
    china = spare_part.china_buying_price if _usable_price(spare_part.china_buying_price) else None
    local = spare_part.local_buying_price if _usable_price(spare_part.local_buying_price) else None
    selling = spare_part.selling_price
    profit, margin = profit_and_margin(buying, selling)
    china_profit, _ = profit_and_margin(china, selling)
    local_profit, _ = profit_and_margin(local, selling)
    difference = abs(china - local) if china is not None and local is not None else None
    cheaper = None
    if difference is not None:
        cheaper = "same" if difference == 0 else (COST_SOURCE_CHINA if china < local else COST_SOURCE_LOCAL)

    def money(value):
        return value.quantize(Decimal("0.01")) if value is not None else None

    return {
        "buying_price": money(buying),
        "china_buying_price": money(spare_part.china_buying_price),
        "local_buying_price": money(spare_part.local_buying_price),
        "preferred_cost_source": spare_part.preferred_cost_source,
        "current_cost_source": spare_part.preferred_cost_source or ("legacy" if spare_part.buying_price is not None else None),
        "current_cost_price": money(buying),
        "selling_price": money(selling),
        "profit_per_unit": money(profit),
        "margin_percent": money(margin),
        "china_profit_per_unit": money(china_profit),
        "local_profit_per_unit": money(local_profit),
        "buying_cost_difference": money(difference),
        "cheaper_source": cheaper,
        "current_stock": stock.quantize(Decimal("0.001")),
        "stock_value_at_buying": money(stock * buying) if buying is not None else None,
        "current_stock_value": money(stock * buying) if buying is not None else None,
        "expected_sales_value": money(stock * selling) if selling is not None else None,
        "expected_gross_profit": money(stock * profit) if profit is not None else None,
    }


def record_price_change(spare_part, before, actor):
    """
    Price history lives in the existing audit_log (action=price_change),
    not in a second logging table. Each row holds the previous and new
    changed financial fields, the actor and the timestamp. Unchanged fields
    are omitted, and an unchanged save creates no history row.
    """
    after = pricing_snapshot(spare_part)
    changed = [field for field in after if before.get(field) != after[field]]
    if not changed:
        return None
    before = {field: str(before[field]) if before[field] is not None else None for field in changed}
    after = {field: str(after[field]) if after[field] is not None else None for field in changed}
    return record_audit(actor, PRICE_CHANGE_ACTION, "spare_part", entity_id=spare_part.id,
                        before=before, after=after)


def price_history(spare_part_id):
    return (
        AuditLog.query.filter_by(action=PRICE_CHANGE_ACTION, entity_type="spare_part", entity_id=str(spare_part_id))
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .all()
    )


# ---------- permanent deletion (Super Admin only) ----------
# A spare part's own history (movements, machine/supplier links) is deleted
# with it, as the Super Admin explicitly requires. Shared lookup masters
# (category, department, machine, supplier) are never cascaded into stock
# history: their references on movements and spare parts are DETACHED
# (set to NULL), so the stock ledger keeps every quantity and nothing
# dangles. Callers own the commit and must roll back on any exception.

def spare_part_deletion_counts(spare_part_id):
    return {
        "movements": SparePartMovement.query.filter_by(spare_part_id=spare_part_id).count(),
        "machine_links": SparePartMachine.query.filter_by(spare_part_id=spare_part_id).count(),
        "supplier_quotes": SparePartSupplier.query.filter_by(spare_part_id=spare_part_id).count(),
        "import_rows_detached": SparePartImportRow.query.filter_by(spare_part_id=spare_part_id).count(),
    }


def permanently_delete_spare_part(spare_part, actor):
    spare_part_id = spare_part.id
    snapshot = spare_part.to_dict(include_pricing=True)
    counts = spare_part_deletion_counts(spare_part_id)

    SparePartMovement.query.filter_by(spare_part_id=spare_part_id).delete(synchronize_session=False)
    SparePartMachine.query.filter_by(spare_part_id=spare_part_id).delete(synchronize_session=False)
    SparePartSupplier.query.filter_by(spare_part_id=spare_part_id).delete(synchronize_session=False)
    # Import rows are provenance only (raw_json keeps the full workbook row),
    # so they are detached rather than destroyed.
    SparePartImportRow.query.filter_by(spare_part_id=spare_part_id).update(
        {"spare_part_id": None}, synchronize_session=False,
    )
    db.session.delete(spare_part)
    db.session.flush()
    record_audit(actor, "permanent_delete", "spare_part", entity_id=spare_part_id,
                 before=snapshot, after={"removed_related": counts})
    return counts


def permanently_delete_category(category, actor):
    snapshot = category.to_dict()
    detached = SparePart.query.filter_by(category_id=category.id).update(
        {"category_id": None}, synchronize_session=False,
    )
    db.session.delete(category)
    db.session.flush()
    counts = {"spare_parts_uncategorized": detached}
    record_audit(actor, "permanent_delete", "spare_part_category", entity_id=snapshot["id"],
                 before=snapshot, after=counts)
    return counts


def permanently_delete_department(department, actor):
    snapshot = department.to_dict()
    movements = SparePartMovement.query.filter_by(department_id=department.id).update(
        {"department_id": None}, synchronize_session=False,
    )
    machines = Machine.query.filter_by(department_id=department.id).update(
        {"department_id": None}, synchronize_session=False,
    )
    db.session.delete(department)
    db.session.flush()
    counts = {"movements_detached": movements, "machines_detached": machines}
    record_audit(actor, "permanent_delete", "spare_part_department", entity_id=snapshot["id"],
                 before=snapshot, after=counts)
    return counts


def permanently_delete_machine(machine, actor):
    snapshot = machine.to_dict()
    links = SparePartMachine.query.filter_by(machine_id=machine.id).delete(synchronize_session=False)
    aliases = MachineAlias.query.filter_by(machine_id=machine.id).delete(synchronize_session=False)
    movements = SparePartMovement.query.filter_by(machine_id=machine.id).update(
        {"machine_id": None}, synchronize_session=False,
    )
    db.session.delete(machine)
    db.session.flush()
    counts = {"spare_part_links_removed": links, "aliases_removed": aliases, "movements_detached": movements}
    record_audit(actor, "permanent_delete", "machine", entity_id=snapshot["id"], before=snapshot, after=counts)
    return counts


def permanently_delete_supplier(supplier, actor):
    snapshot = supplier.to_dict()
    quotes = SparePartSupplier.query.filter_by(supplier_id=supplier.id).delete(synchronize_session=False)
    movements = SparePartMovement.query.filter_by(supplier_id=supplier.id).update(
        {"supplier_id": None}, synchronize_session=False,
    )
    db.session.delete(supplier)
    db.session.flush()
    counts = {"supplier_quotes_removed": quotes, "movements_detached": movements}
    record_audit(actor, "permanent_delete", "spare_supplier", entity_id=snapshot["id"],
                 before=snapshot, after=counts)
    return counts
