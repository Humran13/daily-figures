"""
Filtered Spare Parts inventory report (Low Stock / No Stock / ...) for Print
and PDF export. READ ONLY.

One authoritative builder: the same search (svc.search_spare_parts), the same
ledger-derived stock (movement_svc) and the same status rule
(movement_svc.stock_status_for) the inventory page's list API uses, so a
report can never disagree with the page that produced it. The browser only
sends its filter criteria (stock / q / category_id) — never quantities.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from webapp.models.spare_part_category import SparePartCategory
from webapp.services import spare_part_movement_service as movement_svc
from webapp.services import spare_part_service as svc

KAMPALA = timezone(timedelta(hours=3))
STATUS_LABELS = {"low": "Low Stock", "no_stock": "No Stock", "healthy": "Healthy Stock"}
NO_MATCH_MESSAGE = "No inventory items match the selected filters."
_VALID = ("low", "no_stock", "healthy", "in_stock")


class StockReportError(ValueError):
    pass


def parse_stock_filter(raw):
    """'' / None / 'all' -> None (every status). Otherwise a comma list of
    low | no_stock | healthy | in_stock (in_stock == stock > 0)."""
    raw = (raw or "").strip().lower()
    if raw in ("", "all"):
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts or any(p not in _VALID for p in parts):
        raise StockReportError("invalid stock filter")
    return tuple(dict.fromkeys(parts))


def _matches(statuses, status, stock):
    if statuses is None:
        return True
    return any((status == s) if s != "in_stock" else (stock > 0) for s in statuses)


def _fmt_qty(value):
    if value is None:
        return "-"
    text = format(Decimal(value).normalize(), "f")
    return text


def _status_title(statuses):
    if statuses is None:
        return "ALL STOCK"
    named = [s for s in ("low", "no_stock", "healthy") if s in statuses]
    if "in_stock" in statuses:
        named.append("in_stock")
    labels = {**STATUS_LABELS, "in_stock": "In Stock"}
    return " & ".join(labels[s] for s in named).upper()


def build_report(stock=None, q=None, category_id=None):
    statuses = parse_stock_filter(stock)
    category = None
    if category_id not in (None, ""):
        try:
            category = db_get_category(int(category_id))
        except (TypeError, ValueError):
            raise StockReportError("invalid category_id")
        if category is None:
            raise StockReportError("invalid category_id")
    query = (q or "").strip()

    parts = svc.search_spare_parts(query, category_id=category.id if category else None)
    stocks = movement_svc.bulk_current_stock([p.id for p in parts])
    category_names = {c.id: c.name for c in SparePartCategory.query.all()}

    rows, counts = [], {"low": 0, "no_stock": 0, "healthy": 0}
    for part in parts:
        current = stocks.get(part.id, Decimal("0"))
        status = movement_svc.stock_status_for(part, current)
        if not _matches(statuses, status, current):
            continue
        counts[status] += 1
        rows.append({
            "name": part.display_name,
            "code": part.code or "",
            "category": category_names.get(part.category_id, "Uncategorized"),
            "current_stock": _fmt_qty(current),
            "unit": part.unit or "",
            "minimum_stock": _fmt_qty(part.minimum_stock),
            "status": status,
            "status_label": STATUS_LABELS[status],
        })

    filters = [("Status", "All" if statuses is None else " & ".join(
        {**STATUS_LABELS, "in_stock": "In Stock"}[s] for s in statuses))]
    if query:
        filters.append(("Search", query))
    if category:
        filters.append(("Category", category.name))
    now = datetime.now(timezone.utc).astimezone(KAMPALA)
    return {
        "title": "SPARE PARTS INVENTORY REPORT",
        "subtitle": _status_title(statuses),
        "filters": filters,
        "generated_at": now.strftime("%d %b %Y %H:%M") + " (EAT)",
        "summary": {"total": len(rows), "low": counts["low"], "no_stock": counts["no_stock"],
                    "healthy": counts["healthy"]},
        "rows": rows,
        "message": None if rows else NO_MATCH_MESSAGE,
    }


def db_get_category(category_id):
    from webapp.extensions import db
    return db.session.get(SparePartCategory, category_id)
