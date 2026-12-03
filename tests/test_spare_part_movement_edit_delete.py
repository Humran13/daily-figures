"""Edit / delete of Stock In and Stock Out, plus persistent custom units."""
from decimal import Decimal

from webapp.extensions import db
from webapp.models.audit_log import AuditLog
from webapp.models.spare_part import SparePart
from webapp.models.spare_part_movement import SparePartMovement
from webapp.models.spare_part_unit import SparePartUnit
from webapp.services import spare_part_movement_service as svc
from tests.test_spare_parts import (
    _create_spare_part, _get_or_create_department, _login_spare_parts, _stock_out,
)

BASE = "/api/spare-parts/movements"


def _in(client, part_id, qty, date="2026-12-01"):
    res = client.post(f"{BASE}/stock-in", json={"spare_part_id": part_id, "quantity": str(qty), "date": date})
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def _out(app, client, part_id, qty, date="2026-12-02"):
    res = _stock_out(app, client, part_id, quantity=str(qty), date=date)
    assert res.status_code == 201, res.get_json()
    return res.get_json()


def _balance(part_id):
    stock = svc.current_stock(part_id)
    cache = db.session.get(SparePart, part_id)
    db.session.refresh(cache)
    assert cache.current_stock_cache == stock, "cache must stay equal to the ledger"
    return stock


def _setup(app, client, make_user, role="manager", name="mgr_ed"):
    _login_spare_parts(client, make_user, name, role)
    return _create_spare_part(client)


def test_edit_stock_in_updates_same_row_and_balance(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 100)
    assert _balance(part["id"]) == 100
    res = client.patch(f"{BASE}/{m['id']}", json={"quantity": "80"})
    assert res.status_code == 200, res.get_json()
    assert res.get_json()["id"] == m["id"] and res.get_json()["quantity"].startswith("80")
    assert _balance(part["id"]) == 80
    assert SparePartMovement.query.count() == 1


def test_edit_stock_in_with_other_stock_matches_spec_example(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 100)
    _in(client, part["id"], 50)
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "80"}).status_code == 200
    assert _balance(part["id"]) == 130


def test_edit_stock_out_updates_balance(app, client, make_user):
    part = _setup(app, client, make_user)
    _in(client, part["id"], 100)
    out = _out(app, client, part["id"], 30)
    assert _balance(part["id"]) == 70
    assert client.patch(f"{BASE}/{out['id']}", json={"quantity": "20"}).status_code == 200
    assert _balance(part["id"]) == 80
    assert SparePartMovement.query.count() == 2


def test_edit_stock_out_beyond_available_is_rejected(app, client, make_user):
    part = _setup(app, client, make_user)
    _in(client, part["id"], 100)
    out = _out(app, client, part["id"], 30)
    res = client.patch(f"{BASE}/{out['id']}", json={"quantity": "101"})
    assert res.status_code == 400
    assert _balance(part["id"]) == 70
    assert db.session.get(SparePartMovement, out["id"]).quantity == 30


def test_edit_date_and_remarks_do_not_touch_stock(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 10)
    res = client.patch(f"{BASE}/{m['id']}", json={"date": "2026-11-15", "remarks": "fixed"})
    assert res.status_code == 200
    assert res.get_json()["business_date"] == "2026-11-15" and res.get_json()["remarks"] == "fixed"
    assert _balance(part["id"]) == 10
    assert client.patch(f"{BASE}/{m['id']}", json={"date": "nope"}).status_code == 400


def test_edit_changes_spare_part_and_moves_stock(app, client, make_user):
    a = _setup(app, client, make_user)
    b = _create_spare_part(client)
    m = _in(client, a["id"], 40)
    res = client.patch(f"{BASE}/{m['id']}", json={"spare_part_id": b["id"]})
    assert res.status_code == 200
    assert _balance(a["id"]) == 0 and _balance(b["id"]) == 40


def test_edit_part_change_blocked_when_old_part_would_go_negative(app, client, make_user):
    a = _setup(app, client, make_user)
    b = _create_spare_part(client)
    m = _in(client, a["id"], 40)
    _out(app, client, a["id"], 25)
    res = client.patch(f"{BASE}/{m['id']}", json={"spare_part_id": b["id"]})
    assert res.status_code == 400
    assert _balance(a["id"]) == 15 and _balance(b["id"]) == 0
    assert db.session.get(SparePartMovement, m["id"]).spare_part_id == a["id"]


def test_delete_stock_in_reverses_effect(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 100)
    res = client.delete(f"{BASE}/{m['id']}")
    assert res.status_code == 200 and res.get_json()["status"] == "void"
    assert _balance(part["id"]) == 0


def test_delete_stock_out_restores_stock(app, client, make_user):
    part = _setup(app, client, make_user)
    _in(client, part["id"], 100)
    out = _out(app, client, part["id"], 30)
    assert client.delete(f"{BASE}/{out['id']}").status_code == 200
    assert _balance(part["id"]) == 100


def test_historical_edit_updates_current_balance_not_just_row(app, client, make_user):
    part = _setup(app, client, make_user)
    first = _in(client, part["id"], 100, "2026-12-01")
    out = _out(app, client, part["id"], 20, "2026-12-02")
    third = _in(client, part["id"], 50, "2026-12-03")
    assert _balance(part["id"]) == 130
    assert client.patch(f"{BASE}/{first['id']}", json={"quantity": "80"}).status_code == 200
    assert _balance(part["id"]) == 110
    assert db.session.get(SparePartMovement, out["id"]).quantity == 20
    assert db.session.get(SparePartMovement, third["id"]).quantity == 50


def test_invalid_historical_edit_and_delete_rolled_back(app, client, make_user):
    part = _setup(app, client, make_user)
    first = _in(client, part["id"], 100, "2026-12-01")
    _out(app, client, part["id"], 90, "2026-12-02")
    assert _balance(part["id"]) == 10
    audits_before = AuditLog.query.count()

    res = client.patch(f"{BASE}/{first['id']}", json={"quantity": "50", "remarks": "x", "date": "2026-11-30"})
    assert res.status_code == 400
    assert "negative" in res.get_json()["error"]
    row = db.session.get(SparePartMovement, first["id"])
    assert row.quantity == 100 and row.remarks is None and row.business_date == "2026-12-01"

    res = client.delete(f"{BASE}/{first['id']}")
    assert res.status_code == 400 and "negative" in res.get_json()["error"]
    db.session.refresh(row)
    assert row.status == "active"
    assert _balance(part["id"]) == 10
    assert AuditLog.query.count() == audits_before


def test_edit_and_delete_are_audited(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 100)
    client.patch(f"{BASE}/{m['id']}", json={"quantity": "80"})
    client.delete(f"{BASE}/{m['id']}")
    edit = AuditLog.query.filter_by(action="edit_movement", entity_id=str(m["id"])).one()
    assert edit.username == "mgr_ed" and edit.created_at is not None
    assert edit.to_dict()["before"]["quantity"].startswith("100")
    assert edit.to_dict()["after"]["quantity"].startswith("80")
    delete = AuditLog.query.filter_by(action="delete_movement", entity_id=str(m["id"])).one()
    assert delete.to_dict()["after"]["status"] == "void" and delete.to_dict()["before"]["status"] == "active"


def test_voided_movement_cannot_be_edited_or_deleted_again(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 5)
    client.delete(f"{BASE}/{m['id']}")
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "9"}).status_code == 400
    assert client.delete(f"{BASE}/{m['id']}").status_code == 400
    assert _balance(part["id"]) == 0


def test_adjustments_are_not_editable_here(app, client, make_user):
    part = _setup(app, client, make_user)
    res = client.post(f"{BASE}/adjustment", json={"spare_part_id": part["id"], "quantity": "5", "direction": "in"})
    mid = res.get_json()["id"]
    assert client.patch(f"{BASE}/{mid}", json={"quantity": "9"}).status_code == 400
    assert client.delete(f"{BASE}/{mid}").status_code == 400


def test_discrete_unit_quantity_rule_still_applies_on_edit(app, client, make_user):
    part = _setup(app, client, make_user)
    m = _in(client, part["id"], 5)
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "2.5"}).status_code == 400
    assert _balance(part["id"]) == 5


def test_operator_cannot_edit_or_delete_via_api(app, client, make_user):
    mgr = app.test_client()
    part = _setup(app, mgr, make_user, name="mgr_owner")
    m = _in(mgr, part["id"], 10)
    _login_spare_parts(client, make_user, "op_ed", "operator")
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "1"}).status_code == 403
    assert client.delete(f"{BASE}/{m['id']}").status_code == 403
    assert client.get(f"{BASE}/{m['id']}").status_code == 403
    assert _balance(part["id"]) == 10


def test_other_section_session_cannot_edit(app, client, make_user):
    mgr = app.test_client()
    part = _setup(app, mgr, make_user, name="mgr_sec")
    m = _in(mgr, part["id"], 10)
    make_user("fg_user", "password123", "super_admin")
    assert client.post("/api/login", json={"username": "fg_user", "password": "password123"}).status_code == 200
    res = client.patch(f"{BASE}/{m['id']}", json={"quantity": "1"})
    assert res.status_code == 403 and res.get_json()["error"] == "forbidden_section"
    assert _balance(part["id"]) == 10


def test_super_admin_can_edit(app, client, make_user):
    part = _setup(app, client, make_user, role="super_admin", name="sa_ed")
    m = _in(client, part["id"], 10)
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "7"}).status_code == 200
    assert _balance(part["id"]) == 7


def test_stock_out_edit_validates_required_and_machine_department(app, client, make_user):
    part = _setup(app, client, make_user)
    _in(client, part["id"], 10)
    out = _out(app, client, part["id"], 2)
    assert client.patch(f"{BASE}/{out['id']}", json={"requested_by": ""}).status_code == 400
    other = _get_or_create_department(app, "Other Dept")
    res = client.patch(f"{BASE}/{out['id']}", json={"department_id": other, "requested_by": "Sam"})
    assert res.status_code == 200 and res.get_json()["requested_by"] == "Sam"


# ---------- custom units ----------

def test_units_list_has_defaults_and_not_other(app, client, make_user):
    _setup(app, client, make_user)
    units = client.get("/api/spare-parts/units").get_json()
    assert units[:5] == ["pcs", "rolls", "metres", "sets", "litres"]
    assert "other" not in [u.lower() for u in units]


def test_custom_unit_persists_and_is_reused_case_insensitively(app, client, make_user):
    _setup(app, client, make_user)
    part = _create_spare_part(client, unit="Boxes")
    assert part["unit"] == "Boxes"
    assert "Boxes" in client.get("/api/spare-parts/units").get_json()
    for variant in ("boxes", " BOXES ", "Boxes "):
        again = _create_spare_part(client, unit=variant)
        assert again["unit"] == "Boxes"
    assert SparePartUnit.query.filter_by(name_key="boxes").count() == 1
    assert client.get("/api/spare-parts/units").get_json().count("Boxes") == 1


def test_custom_unit_visible_to_stock_in_and_out_movements(app, client, make_user):
    _setup(app, client, make_user)
    part = _create_spare_part(client, unit="Boxes")
    m = _in(client, part["id"], 3)
    assert m["unit_snapshot"] == "Boxes"
    out = _out(app, client, part["id"], 1)
    assert out["unit_snapshot"] == "Boxes"
    # still selected correctly when the movement is edited
    assert client.get(f"{BASE}/{m['id']}").get_json()["unit_snapshot"] == "Boxes"
    assert client.patch(f"{BASE}/{m['id']}", json={"quantity": "4"}).status_code == 200


def test_edit_part_unit_to_custom_unit(app, client, make_user):
    _setup(app, client, make_user)
    part = _create_spare_part(client)
    res = client.patch(f"/api/spare-parts/{part['id']}", json={"unit": " crates "})
    assert res.status_code == 200 and res.get_json()["unit"] == "crates"
    res = client.patch(f"/api/spare-parts/{part['id']}", json={"unit": "CRATES"})
    assert res.get_json()["unit"] == "crates"


def test_unit_validation_rejects_blank_other_and_too_long(app, client, make_user):
    _setup(app, client, make_user)
    for bad in ("   ", "Other", " other ", "x" * 21):
        res = client.post("/api/spare-parts", json={"name": "Thing " + str(len(bad)) + bad[:1], "unit": bad})
        assert res.status_code == 400, bad
    assert client.post("/api/spare-parts", json={"name": "Blank unit", "unit": "  "}).get_json()["error"] == "Enter a unit name."
    assert SparePartUnit.query.filter(SparePartUnit.name_key.in_(["other", ""])).count() == 0


def test_failed_part_create_does_not_persist_new_unit(app, client, make_user):
    _setup(app, client, make_user)
    res = client.post("/api/spare-parts", json={"name": "", "unit": "Drums"})
    assert res.status_code == 400
    assert "Drums" not in client.get("/api/spare-parts/units").get_json()


def test_units_survive_session_change(app, client, make_user):
    _setup(app, client, make_user)
    _create_spare_part(client, unit="Boxes")
    other = app.test_client()
    _login_spare_parts(other, make_user, "viewer_u", "operator")
    assert "Boxes" in other.get("/api/spare-parts/units").get_json()
