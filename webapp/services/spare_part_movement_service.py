"""
Spare Parts movement ledger — the authoritative source of current stock.
Concurrency idiom matches the rest of the house (see
correction_request_service.consume_grant()): a conditional atomic
UPDATE + rowcount check, never SELECT ... FOR UPDATE. SparePart.
current_stock_cache exists ONLY as that concurrency gate; every display
path below independently sums the ledger in Decimal, so the two can
always be proven equal (see tests/test_spare_parts.py's reconciliation
test) rather than trusting the cache blindly.
"""
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, update

from webapp.extensions import db
from webapp.models.spare_part import SparePart, is_discrete_unit
from webapp.models.spare_part_movement import (
    DECREASING_TYPES, INCREASING_TYPES, MOVEMENT_ADJUSTMENT_IN, MOVEMENT_ADJUSTMENT_OUT,
    MOVEMENT_STOCK_IN, MOVEMENT_STOCK_OUT, MOVEMENT_TYPES, REASON_OPENING_BALANCE,
    STATUS_ACTIVE, STATUS_VOID, SparePartMovement,
)
from webapp.services.audit_service import record_audit
from webapp.services.business_calendar import business_today


class SparePartMovementError(ValueError):
    pass


class InsufficientStockError(SparePartMovementError):
    pass


def current_stock(spare_part_id):
    """Authoritative current stock, derived from the ledger in Decimal —
    never trusts SparePart.current_stock_cache for display purposes."""
    total = Decimal("0")
    rows = (
        db.session.query(SparePartMovement.movement_type, SparePartMovement.quantity)
        .filter(SparePartMovement.spare_part_id == spare_part_id, SparePartMovement.status == STATUS_ACTIVE)
        .all()
    )
    for movement_type, quantity in rows:
        if movement_type in INCREASING_TYPES:
            total += quantity
        else:
            total -= quantity
    return total


def bulk_current_stock(spare_part_ids):
    """
    Authoritative current stock for MANY parts in one query — the same
    ledger derivation as current_stock() above, just grouped, so screens
    like Consumption & Procurement Planning never do one query per row
    (see spare_part_planning_service.py). Returns a dict keyed by every id
    in `spare_part_ids`, defaulting absent/no-movement parts to Decimal(0).
    """
    ids = list(spare_part_ids)
    stocks = {pid: Decimal("0") for pid in ids}
    if not ids:
        return stocks
    rows = (
        db.session.query(SparePartMovement.spare_part_id, SparePartMovement.movement_type, SparePartMovement.quantity)
        .filter(SparePartMovement.spare_part_id.in_(ids), SparePartMovement.status == STATUS_ACTIVE)
        .all()
    )
    for spare_part_id, movement_type, quantity in rows:
        if movement_type in INCREASING_TYPES:
            stocks[spare_part_id] = stocks.get(spare_part_id, Decimal("0")) + quantity
        else:
            stocks[spare_part_id] = stocks.get(spare_part_id, Decimal("0")) - quantity
    return stocks


def is_low_stock(spare_part, stock=None):
    stock = current_stock(spare_part.id) if stock is None else stock
    return stock_status_for(spare_part, stock) == "low"


def stock_status_for(spare_part, stock=None):
    """Return one mutually-exclusive inventory state.

    A positive-stock part without a configured threshold is healthy. This is
    the existing low-stock meaning (no threshold never raised an alert), made
    explicit rather than inventing an arbitrary fallback threshold.
    """
    stock = current_stock(spare_part.id) if stock is None else stock
    if stock <= 0:
        return "no_stock"
    if spare_part.minimum_stock is not None and stock <= spare_part.minimum_stock:
        return "low"
    return "healthy"


def validate_quantity_for_unit(quantity, unit, field="quantity", *, allow_zero=False):
    if quantity is None or not quantity.is_finite():
        raise SparePartMovementError(f"{field} must be a finite number")
    if quantity < 0 or (quantity == 0 and not allow_zero):
        qualifier = "zero or greater" if allow_zero else "greater than zero"
        raise SparePartMovementError(f"{field} must be {qualifier}")
    if is_discrete_unit(unit) and quantity != quantity.to_integral_value():
        raise SparePartMovementError(f"{field} must be a whole number for unit '{unit}'")
    return quantity


def _increase_cache(spare_part_id, quantity):
    db.session.execute(
        update(SparePart).where(SparePart.id == spare_part_id)
        .values(current_stock_cache=SparePart.current_stock_cache + quantity)
    )


def _decrease_cache(spare_part_id, quantity):
    result = db.session.execute(
        update(SparePart).where(SparePart.id == spare_part_id, SparePart.current_stock_cache >= quantity)
        .values(current_stock_cache=SparePart.current_stock_cache - quantity)
    )
    if result.rowcount == 0:
        raise InsufficientStockError("Insufficient stock for this operation.")


def _create_movement(*, spare_part, movement_type, quantity, user, business_date=None, **fields):
    if movement_type not in MOVEMENT_TYPES:
        raise SparePartMovementError(f"movement_type must be one of {MOVEMENT_TYPES}")
    validate_quantity_for_unit(quantity, spare_part.unit)
    if not spare_part.active:
        raise SparePartMovementError("Cannot record a movement against an inactive spare part")

    if movement_type in DECREASING_TYPES:
        _decrease_cache(spare_part.id, quantity)
    else:
        _increase_cache(spare_part.id, quantity)

    movement = SparePartMovement(
        business_date=business_date or business_today(),
        spare_part_id=spare_part.id,
        movement_type=movement_type,
        quantity=quantity,
        unit_snapshot=spare_part.unit,
        entered_by_user_id=user.id,
        status=STATUS_ACTIVE,
        **fields,
    )
    db.session.add(movement)
    db.session.flush()
    return movement


def record_stock_in(spare_part, quantity, user, *, business_date=None, supplier_id=None,
                     reference_doc=None, remarks=None):
    return _create_movement(
        spare_part=spare_part, movement_type=MOVEMENT_STOCK_IN, quantity=quantity, user=user,
        business_date=business_date, supplier_id=supplier_id, reference_doc=reference_doc, remarks=remarks,
    )


def record_stock_out(spare_part, quantity, user, *, business_date=None, requested_by=None,
                      approved_by=None, remarks=None, department_id=None, machine_id=None):
    if not requested_by:
        raise SparePartMovementError("requested_by is required for Stock Out")
    if machine_id is not None and department_id is not None:
        from webapp.models.machine import Machine
        machine = db.session.get(Machine, machine_id)
        if machine is None:
            raise SparePartMovementError("unknown machine_id")
        if machine.department_id is not None and machine.department_id != department_id:
            raise SparePartMovementError(
                "This machine belongs to a different department than the one selected."
            )
    return _create_movement(
        spare_part=spare_part, movement_type=MOVEMENT_STOCK_OUT, quantity=quantity, user=user,
        business_date=business_date, requested_by=requested_by, approved_by=approved_by, remarks=remarks,
        department_id=department_id, machine_id=machine_id,
    )


def record_adjustment(spare_part, quantity, direction, user, *, business_date=None, reason=None, remarks=None):
    """direction: 'in' or 'out'. Opening Balance is an 'in' adjustment with reason=REASON_OPENING_BALANCE."""
    movement_type = MOVEMENT_ADJUSTMENT_IN if direction == "in" else MOVEMENT_ADJUSTMENT_OUT
    if direction not in ("in", "out"):
        raise SparePartMovementError("direction must be 'in' or 'out'")
    return _create_movement(
        spare_part=spare_part, movement_type=movement_type, quantity=quantity, user=user,
        business_date=business_date, reason=reason, remarks=remarks,
    )


def record_stock_count(spare_part, counted_quantity, user, *, business_date=None, reason=None, remarks=None):
    """Record a physical count as a compensating ledger movement.

    The ledger remains authoritative. Both compared quantities are stored on
    the new movement so the correction can be reconstructed later.
    """
    validate_quantity_for_unit(counted_quantity, spare_part.unit, "counted_quantity", allow_zero=True)
    if not spare_part.active:
        raise SparePartMovementError("Cannot record a movement against an inactive spare part")
    reason = (reason or "").strip()
    if not reason:
        raise SparePartMovementError("A reason is required for a stock count correction")
    before = current_stock(spare_part.id)
    difference = counted_quantity - before
    movement_type = MOVEMENT_ADJUSTMENT_IN if difference >= 0 else MOVEMENT_ADJUSTMENT_OUT
    magnitude = abs(difference)

    if magnitude == 0:
        movement = SparePartMovement(
            business_date=business_date or business_today(), spare_part_id=spare_part.id,
            movement_type=movement_type, quantity=Decimal("0"), unit_snapshot=spare_part.unit,
            entered_by_user_id=user.id, status=STATUS_ACTIVE, reason=reason, remarks=remarks,
            system_quantity_before=before, counted_quantity=counted_quantity,
        )
        db.session.add(movement)
        db.session.flush()
        return movement

    return _create_movement(
        spare_part=spare_part, movement_type=movement_type, quantity=magnitude, user=user,
        business_date=business_date, reason=reason, remarks=remarks,
        system_quantity_before=before, counted_quantity=counted_quantity,
    )


def stock_count_reason_suggestions(query=None, limit=15):
    """
    Distinct previously-used Physical Stock Count reasons, for the Reason
    "memory" autocomplete. A movement is identified as a genuine stock count
    (rather than any other adjustment, opening balance, or void) solely by
    having BOTH system_quantity_before and counted_quantity set — never by
    inspecting its reason text — so internal values like opening_balance
    can never surface here. Deduplicated case/whitespace-insensitively,
    keeping the first-seen spelling as the display value, then ranked by
    rank_suggestions.
    """
    from webapp.services.spare_part_service import normalize_text, rank_suggestions

    rows = (
        db.session.query(SparePartMovement.reason)
        .filter(
            SparePartMovement.system_quantity_before.isnot(None),
            SparePartMovement.counted_quantity.isnot(None),
            SparePartMovement.reason.isnot(None),
        )
        .distinct()
        .all()
    )
    seen = {}
    for (raw_reason,) in rows:
        display = normalize_text(raw_reason)
        if not display:
            continue
        seen.setdefault(display.casefold(), display)
    return rank_suggestions(list(seen.values()), query, limit=min(max(limit, 1), 20))


def record_opening_balance(spare_part, quantity, user, *, business_date=None, remarks=None):
    return record_adjustment(spare_part, quantity, "in", user, business_date=business_date,
                              reason=REASON_OPENING_BALANCE, remarks=remarks)


def void_movement(movement, user, reason):
    if movement.status == STATUS_VOID:
        raise SparePartMovementError("Movement is already void")
    if not reason:
        raise SparePartMovementError("A reason is required to void a movement")

    # Inverse of the original effect — a voided STOCK_OUT/ADJUSTMENT_OUT
    # gives stock back, a voided STOCK_IN/ADJUSTMENT_IN takes it away
    # again (rejected below if that would go negative).
    if movement.movement_type in DECREASING_TYPES:
        _increase_cache(movement.spare_part_id, movement.quantity)
    else:
        try:
            _decrease_cache(movement.spare_part_id, movement.quantity)
        except InsufficientStockError:
            raise SparePartMovementError(
                "Cannot void: reversing this movement would make current stock negative."
            ) from None

    movement.status = STATUS_VOID
    movement.voided_by = user.id
    from webapp.services.business_calendar import utcnow
    movement.voided_at = utcnow()
    movement.void_reason = reason
    db.session.flush()
    return movement


EDITABLE_TYPES = (MOVEMENT_STOCK_IN, MOVEMENT_STOCK_OUT)
NEGATIVE_EDIT_MESSAGE = (
    "Cannot change this transaction because it would make available stock negative "
    "after later Stock Out transactions."
)
NEGATIVE_DELETE_MESSAGE = (
    "Cannot delete this transaction because it would make available stock negative "
    "after later Stock Out transactions."
)


def _apply_effect(spare_part_id, movement_type, quantity, *, reverse=False):
    """Apply (or reverse) one movement's effect on the concurrency-gate cache.
    Decreases are conditional, so a change that would drive the balance below
    zero raises InsufficientStockError and the caller rolls everything back."""
    decreasing = movement_type in DECREASING_TYPES
    if reverse:
        decreasing = not decreasing
    if decreasing:
        _decrease_cache(spare_part_id, quantity)
    else:
        _increase_cache(spare_part_id, quantity)


def _assert_ledger_not_negative(spare_part_ids, message):
    """Belt and braces: after the change, the ledger (the authority) must
    still derive a non-negative balance for every affected part."""
    for spare_part_id in set(spare_part_ids):
        if current_stock(spare_part_id) < 0:
            raise SparePartMovementError(message)


def edit_movement(movement, changes):
    """
    Edit a Stock In / Stock Out IN PLACE (same id, no compensating row).
    The old effect is reversed and the new one applied inside the caller's
    single transaction; any failure raises and the caller rolls back, so the
    original row and every balance stay untouched.

    `changes` may contain: spare_part_id, quantity, date, remarks, and the
    type-specific fields (supplier_id/reference_doc for Stock In;
    requested_by/approved_by/department_id/machine_id for Stock Out).
    """
    if movement.status != STATUS_ACTIVE:
        raise SparePartMovementError("A voided movement cannot be edited")
    if movement.movement_type not in EDITABLE_TYPES:
        raise SparePartMovementError("Only Stock In and Stock Out records can be edited here")

    old_part_id = movement.spare_part_id
    old_quantity = movement.quantity
    new_part = db.session.get(SparePart, changes.get("spare_part_id", old_part_id))
    if new_part is None:
        raise SparePartMovementError("unknown spare_part_id")
    if new_part.id != old_part_id and not new_part.active:
        raise SparePartMovementError("Cannot record a movement against an inactive spare part")

    new_quantity = changes.get("quantity", old_quantity)
    unit = new_part.unit if new_part.id != old_part_id else (movement.unit_snapshot or new_part.unit)
    validate_quantity_for_unit(new_quantity, unit)

    if "date" in changes:
        try:
            date.fromisoformat(str(changes["date"]))
        except (TypeError, ValueError):
            raise SparePartMovementError("date must be YYYY-MM-DD") from None
        movement.business_date = str(changes["date"])
    if "remarks" in changes:
        movement.remarks = changes["remarks"]

    if movement.movement_type == MOVEMENT_STOCK_IN:
        for field in ("supplier_id", "reference_doc"):
            if field in changes:
                setattr(movement, field, changes[field])
    else:
        requested_by = changes.get("requested_by", movement.requested_by)
        if not requested_by:
            raise SparePartMovementError("requested_by is required for Stock Out")
        department_id = changes.get("department_id", movement.department_id)
        if not department_id:
            raise SparePartMovementError("department_id is required for Stock Out")
        machine_id = changes.get("machine_id", movement.machine_id)
        if machine_id is not None:
            from webapp.models.machine import Machine
            machine = db.session.get(Machine, machine_id)
            if machine is None:
                raise SparePartMovementError("unknown machine_id")
            if machine.department_id is not None and machine.department_id != department_id:
                raise SparePartMovementError(
                    "This machine belongs to a different department than the one selected."
                )
        movement.requested_by = requested_by
        movement.approved_by = changes.get("approved_by", movement.approved_by)
        movement.department_id = department_id
        movement.machine_id = machine_id

    try:
        if new_part.id == old_part_id:
            increasing = movement.movement_type in INCREASING_TYPES
            delta = new_quantity - old_quantity if increasing else old_quantity - new_quantity
            if delta > 0:
                _increase_cache(old_part_id, delta)
            elif delta < 0:
                _decrease_cache(old_part_id, -delta)
        else:
            _apply_effect(old_part_id, movement.movement_type, old_quantity, reverse=True)
            _apply_effect(new_part.id, movement.movement_type, new_quantity)
    except InsufficientStockError:
        raise SparePartMovementError(NEGATIVE_EDIT_MESSAGE) from None

    if new_part.id != old_part_id:
        movement.spare_part_id = new_part.id
        movement.unit_snapshot = new_part.unit
    movement.quantity = new_quantity
    db.session.flush()
    _assert_ledger_not_negative([old_part_id, new_part.id], NEGATIVE_EDIT_MESSAGE)
    return movement


def delete_movement(movement, user, reason=None):
    """Delete = soft-void (audit-safe, same mechanism as the existing void):
    the stock effect is reversed and the row is kept, flagged void, with who/when."""
    if movement.movement_type not in EDITABLE_TYPES:
        raise SparePartMovementError("Only Stock In and Stock Out records can be deleted here")
    try:
        void_movement(movement, user, (reason or "").strip() or "Deleted from movement history")
    except SparePartMovementError as e:
        if "negative" in str(e):
            raise SparePartMovementError(NEGATIVE_DELETE_MESSAGE) from None
        raise
    _assert_ledger_not_negative([movement.spare_part_id], NEGATIVE_DELETE_MESSAGE)
    return movement


# ---------- shared history filter/query (screen + exports use the same rows) ----------

def movement_history_args(args):
    exact_date = args.get("date")
    date_from = args.get("date_from") or exact_date
    date_to = args.get("date_to") or exact_date
    return {
        "date_from": date_from,
        "date_to": date_to,
        "month": args.get("month"),
        "spare_part_id": int(args["spare_part_id"]) if args.get("spare_part_id") else None,
        "machine_id": int(args["machine_id"]) if args.get("machine_id") else None,
        "movement_type": args.get("movement_type"),
        "requested_by": args.get("requested_by"),
    }


def movement_history(date_from=None, date_to=None, month=None, spare_part_id=None,
                      machine_id=None, movement_type=None, requested_by=None):
    query = SparePartMovement.query
    if month:
        query = query.filter(SparePartMovement.business_date.like(f"{month}%"))
    else:
        if date_from:
            query = query.filter(SparePartMovement.business_date >= date_from)
        if date_to:
            query = query.filter(SparePartMovement.business_date <= date_to)
    if spare_part_id:
        query = query.filter(SparePartMovement.spare_part_id == spare_part_id)
    if movement_type:
        query = query.filter(SparePartMovement.movement_type == movement_type)
    if requested_by:
        query = query.filter(SparePartMovement.requested_by.ilike(f"%{requested_by}%"))
    if machine_id:
        from webapp.models.spare_part import SparePartMachine
        query = query.join(SparePartMachine, SparePartMachine.spare_part_id == SparePartMovement.spare_part_id)
        query = query.filter(SparePartMachine.machine_id == machine_id)
    return query.order_by(SparePartMovement.business_date.desc(), SparePartMovement.id.desc()).all()


def movement_history_data(args):
    values = movement_history_args(args)
    return values, movement_history(**values)


# ---------- Requested By / Approved By suggestions ----------
# Reuses existing data sources only — active app usernames plus whatever
# free-text names have already been typed into the ledger. Never creates
# a user account; free typing always remains valid regardless of whether
# a name appears here. Requested By and Approved By deliberately share
# this ONE pool (a name typed under either field becomes suggestible
# under both) — these are person-name suggestions, not role assignments.

def people_suggestions(query=None, limit=15):
    """
    Shared "People memory" for Stock Out's Requested By / Approved By.
    Sourced from active application usernames plus every historical
    SparePartMovement.requested_by/approved_by value, REGARDLESS of
    movement status — a voided Stock Out reverses the stock transaction,
    it does not retroactively prove the named person never existed, so
    voided rows remain a valid suggestion source here (unlike every
    quantity/consumption aggregate elsewhere in this module, which
    excludes them).

    Deduplicated case/whitespace-insensitively (" Mr.  Nsereko " and
    "mr. nsereko" are the same suggestion), keeping the first-seen
    spelling as the display value — old movement rows are never rewritten.

    With no query: returns the full deduplicated set, alphabetical,
    capped at 50 (the existing contract GET .../people with no `q` has
    always had). With a query: ranks via rank_suggestions() (exact >
    starts-with > word-start > contains, case-insensitive) and caps at
    `limit`, so a keystroke-driven autocomplete dropdown never dumps the
    whole list.
    """
    from webapp.models.user import User
    from webapp.services.spare_part_service import normalize_text, rank_suggestions

    seen = {}
    for (username,) in db.session.query(User.username).filter_by(active=True).all():
        display = normalize_text(username)
        if display:
            seen.setdefault(display.casefold(), display)
    for column in (SparePartMovement.requested_by, SparePartMovement.approved_by):
        for (value,) in db.session.query(column).filter(column.isnot(None)).distinct().all():
            display = normalize_text(value)
            if display:
                seen.setdefault(display.casefold(), display)

    names = list(seen.values())
    if not query:
        return sorted(names)[:50]
    return rank_suggestions(names, query, limit=limit)


MOST_ISSUED_PERIODS = {"30": 30, "90": 90, "180": 180, "365": 365, "all": None}


def most_issued_spare_parts(days=365, limit=5):
    """
    Top spare parts by total ACTIVE Stock Out quantity over the trailing
    `days` business days (None = all time), using business_date (an ISO
    "YYYY-MM-DD" string, so a plain >= comparison is a valid date range)
    rather than created_at. Only genuine active STOCK_OUT movements count
    — never Stock In, adjustments, opening balances, stock-count
    corrections, or voided rows. Each result keeps its own unit; different
    spare parts' quantities are never summed together, only ranked by
    their own numeric total. Tie-break: quantity desc, then issue-event
    count desc, then display name asc, for a deterministic order.
    """
    query = db.session.query(
        SparePartMovement.spare_part_id,
        func.sum(SparePartMovement.quantity).label("total_quantity"),
        func.count(SparePartMovement.id).label("issue_count"),
    ).filter(
        SparePartMovement.movement_type == MOVEMENT_STOCK_OUT,
        SparePartMovement.status == STATUS_ACTIVE,
    )
    if days is not None:
        cutoff = (date.fromisoformat(business_today()) - timedelta(days=days)).isoformat()
        query = query.filter(SparePartMovement.business_date >= cutoff)
    rows = query.group_by(SparePartMovement.spare_part_id).all()
    if not rows:
        return []

    parts = {
        p.id: p for p in SparePart.query.filter(SparePart.id.in_([r.spare_part_id for r in rows])).all()
    }
    results = []
    for row in rows:
        part = parts.get(row.spare_part_id)
        if part is None:
            continue
        results.append({
            "spare_part_id": part.id, "name": part.name, "specifications": part.specifications,
            "display_name": part.display_name, "unit": part.unit,
            "total_quantity": str(row.total_quantity), "issue_count": int(row.issue_count),
        })
    results.sort(key=lambda r: (-Decimal(r["total_quantity"]), -r["issue_count"], r["display_name"].lower()))
    return results[:limit]


# ---------- dashboard ----------

def dashboard_summary():
    today = business_today()
    parts = SparePart.query.filter_by(active=True).all()
    stocks = {p.id: current_stock(p.id) for p in parts}

    stock_in_today = (
        SparePartMovement.query.filter_by(movement_type=MOVEMENT_STOCK_IN, status=STATUS_ACTIVE, business_date=today)
        .count()
    )
    stock_out_today = (
        SparePartMovement.query.filter_by(movement_type=MOVEMENT_STOCK_OUT, status=STATUS_ACTIVE, business_date=today)
        .count()
    )
    statuses = {p.id: stock_status_for(p, stocks[p.id]) for p in parts}
    low_stock_list = [
        {
            "id": p.id, "name": p.name, "specifications": p.specifications,
            "display_name": p.display_name, "unit": p.unit,
            "current_stock": str(stocks[p.id]), "minimum_stock": str(p.minimum_stock),
        }
        for p in parts if statuses[p.id] == "low"
    ]
    recent = (
        SparePartMovement.query.filter_by(status=STATUS_ACTIVE)
        .order_by(SparePartMovement.created_at.desc()).limit(10).all()
    )

    part_names = {p.id: p.display_name for p in SparePart.query.all()}
    recent_movements = []
    for movement in recent:
        row = movement.to_dict()
        row["spare_part_display_name"] = part_names.get(movement.spare_part_id, "")
        recent_movements.append(row)

    return {
        "total_active_spare_parts": len(parts),
        "healthy_stock_count": sum(1 for status in statuses.values() if status == "healthy"),
        "current_stock_items": sum(1 for v in stocks.values() if v > 0),
        "low_stock_count": len(low_stock_list),
        "no_stock_count": sum(1 for status in statuses.values() if status == "no_stock"),
        "low_stock": low_stock_list,
        "stock_in_today": stock_in_today,
        "stock_out_today": stock_out_today,
        "recent_movements": recent_movements,
    }
