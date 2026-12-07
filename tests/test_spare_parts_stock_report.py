"""Spare Parts inventory: Print / PDF of the CURRENT FILTERED stock list."""
import pytest

from tests.test_spare_parts import _create_spare_part, _login_spare_parts
from webapp.extensions import db
from webapp.models.spare_part_movement import SparePartMovement
from webapp.services.spare_part_stock_report_pdf import render_pdf
from webapp.services import spare_part_stock_report_service as report_svc

URL = "/api/spare-parts/stock-report"


def _category(client, name):
    return client.post("/api/spare-parts/categories", json={"name": name}).get_json()["id"]


def _stock_in(client, part, qty):
    res = client.post("/api/spare-parts/movements/stock-in", json={"spare_part_id": part["id"], "quantity": str(qty)})
    assert res.status_code == 201, res.get_json()


@pytest.fixture
def inv(app, client, make_user):
    _login_spare_parts(client, make_user, "rep_mgr", "manager")
    mech, elec = _category(client, "Mechanical"), _category(client, "Electrical")
    data = {}

    def add(key, name, cat, minimum, stock):
        body = {"name": name, "unit": "pcs", "category_id": cat, "code": f"C-{key}"}
        if minimum is not None:
            body["minimum_stock"] = str(minimum)
        part = _create_spare_part(client, model=None, size=None, **body)
        if stock:
            _stock_in(client, part, stock)
        data[key] = part

    add("A", "Bearing Alpha", mech, 10, 5)      # low
    add("B", "Bearing Beta", mech, 10, 0)       # no stock
    add("C", "Relay Gamma", elec, 5, 0)         # no stock
    add("D", "Fuse Delta", elec, 5, 3)          # low
    add("E", "Belt Epsilon", mech, 5, 50)       # healthy
    add("F", "Cable Zeta", elec, None, 2)       # healthy (no threshold)
    data["mech"], data["elec"] = mech, elec
    return data


def _names(res):
    return sorted(r["name"] for r in res.get_json()["rows"])


def _page_names(client, query):
    """What the inventory page itself shows for the same filters."""
    return sorted(p["display_name"] for p in client.get("/api/spare-parts?" + query).get_json())


def test_all_matches_every_active_part(client, inv):
    res = client.get(URL)
    assert res.status_code == 200
    assert res.get_json()["summary"] == {"total": 6, "low": 2, "no_stock": 2, "healthy": 2}


def test_low_stock_only(client, inv):
    res = client.get(URL + "?stock=low")
    assert _names(res) == ["Bearing Alpha", "Fuse Delta"]
    body = res.get_json()
    assert body["subtitle"] == "LOW STOCK" and body["filters"] == [["Status", "Low Stock"]]
    assert {r["status"] for r in body["rows"]} == {"low"}
    assert body["summary"] == {"total": 2, "low": 2, "no_stock": 0, "healthy": 0}


def test_no_stock_only(client, inv):
    res = client.get(URL + "?stock=no_stock")
    assert _names(res) == ["Bearing Beta", "Relay Gamma"]
    assert res.get_json()["subtitle"] == "NO STOCK"
    assert res.get_json()["summary"]["no_stock"] == 2 == res.get_json()["summary"]["total"]


def test_low_and_no_stock_combined(client, inv):
    body = client.get(URL + "?stock=low,no_stock").get_json()
    assert len(body["rows"]) == 4 and body["subtitle"] == "LOW STOCK & NO STOCK"
    assert body["summary"] == {"total": 4, "low": 2, "no_stock": 2, "healthy": 0}


def test_search_plus_status(client, inv):
    body = client.get(URL + "?stock=low&q=Bearing").get_json()
    assert [r["name"] for r in body["rows"]] == ["Bearing Alpha"]
    assert ["Search", "Bearing"] in body["filters"]
    assert body["summary"]["total"] == 1


def test_category_plus_status(client, inv):
    body = client.get(f"{URL}?stock=no_stock&category_id={inv['elec']}").get_json()
    assert [r["name"] for r in body["rows"]] == ["Relay Gamma"]
    assert ["Category", "Electrical"] in body["filters"]
    assert body["rows"][0]["category"] == "Electrical"


@pytest.mark.parametrize("query", ["stock=low", "stock=no_stock", "stock=low&q=Bearing", "stock=healthy",
                                   "stock=no_stock&category_id={elec}", "stock=in_stock"])
def test_report_rows_equal_what_the_inventory_page_shows(client, inv, query):
    query = query.format(elec=inv["elec"])
    assert _names(client.get(URL + "?" + query)) == _page_names(client, query)


def test_report_never_trusts_client_quantities(client, inv):
    res = client.get(URL + "?stock=no_stock&current_stock=999&status=low&rows=forged")
    assert _names(res) == ["Bearing Beta", "Relay Gamma"]


def test_stock_is_authoritative_at_generation_time(client, inv):
    assert "Bearing Alpha" in _names(client.get(URL + "?stock=low"))
    _stock_in(client, inv["A"], 100)  # stock changes after the page was loaded
    assert "Bearing Alpha" not in _names(client.get(URL + "?stock=low"))
    row = next(r for r in client.get(URL + "?q=Alpha").get_json()["rows"])
    assert row["current_stock"] == "105" and row["status"] == "healthy"


def test_existing_rules_unchanged(inv):
    from webapp.models.spare_part import SparePart
    from webapp.services import spare_part_movement_service as m
    from decimal import Decimal
    part = db.session.get(SparePart, inv["A"]["id"])
    assert m.stock_status_for(part, Decimal("0")) == "no_stock"
    assert m.stock_status_for(part, Decimal("-1")) == "no_stock"
    assert m.stock_status_for(part, Decimal("10")) == "low"      # <= minimum
    assert m.stock_status_for(part, Decimal("10.5")) == "healthy"


def test_zero_results_is_explicit_and_never_the_full_inventory(client, inv):
    body = client.get(URL + "?stock=low&q=nonexistentthing").get_json()
    assert body["rows"] == [] and body["message"] == "No inventory items match the selected filters."
    assert body["summary"]["total"] == 0
    pdf = client.get(URL + ".pdf?stock=low&q=nonexistentthing")
    assert pdf.status_code == 404 and pdf.get_json()["error"] == "No inventory items match the selected filters."


def test_pdf_headers_and_selectable_text(client, inv):
    res = client.get(URL + ".pdf?stock=low&q=Bearing")
    assert res.status_code == 200 and res.mimetype == "application/pdf" and res.data.startswith(b"%PDF")
    assert "attachment" in res.headers["Content-Disposition"] and "low-stock" in res.headers["Content-Disposition"]
    assert res.headers["Cache-Control"] == "no-store"
    report = report_svc.build_report("low", "Bearing")
    text = render_pdf(report, compress=False).decode("latin-1")
    for expected in ("SPARE PARTS INVENTORY REPORT", "LOW STOCK", "Status: Low Stock", "Search: Bearing", "Bearing Alpha",
                     "Total filtered items", "Generated:", inv["A"]["code"]):
        assert expected in text, expected
    for absent in ("Bearing Beta", "Relay Gamma", "Belt Epsilon", "Fuse Delta"):
        assert absent not in text


def test_pdf_no_stock_has_only_no_stock_rows(client, inv):
    text = render_pdf(report_svc.build_report("no_stock"), compress=False).decode("latin-1")
    assert "Bearing Beta" in text and "Relay Gamma" in text and "Bearing Alpha" not in text and "Fuse Delta" not in text
    # "Low Stock" appears once (summary card, count 0); "No Stock" = card + the two rows
    assert text.count("(No Stock)") == 3 and text.count("(Low Stock)") == 1 and "(Healthy Stock)" not in text


def test_invalid_filters_rejected(client, inv):
    assert client.get(URL + "?stock=bogus").status_code == 400
    assert client.get(URL + ".pdf?category_id=abc").status_code == 400
    assert client.get(URL + "?category_id=99999").status_code == 400


def test_report_is_read_only(client, inv):
    before = SparePartMovement.query.count()
    client.get(URL + "?stock=low"); client.get(URL + ".pdf?stock=no_stock")
    assert SparePartMovement.query.count() == before


def test_many_rows_paginate_without_dropping_any(client, make_user):
    _login_spare_parts(client, make_user, "rep_many", "manager")
    for i in range(70):
        _create_spare_part(client, name=f"Washer {i:03d}", model=None, size=None, unit="pcs")
    report = report_svc.build_report("no_stock")
    assert report["summary"]["total"] == 70
    pdf = render_pdf(report, compress=False)
    assert pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages") >= 2
    text = pdf.decode("latin-1")
    assert all(f"Washer {i:03d}" in text for i in range(70))


# ---------- authorization ----------

def test_unauthenticated_denied(client):
    assert client.get(URL).status_code == 401 and client.get(URL + ".pdf").status_code == 401


def test_other_section_session_cannot_call_report(app, client, make_user):
    from webapp.models.section import Section
    from webapp.services import section_access_service as sas
    user = make_user("fg_user", "password123", "manager")
    sas.ensure_seeded()
    sas.set_sections_for_user(user, ["finished_goods"], user)
    db.session.commit()
    assert client.post("/api/login", json={"username": "fg_user", "password": "password123",
                                           "section": "finished_goods"}).status_code == 200
    for path in (URL, URL + ".pdf?stock=low"):
        res = client.get(path)
        assert res.status_code == 403 and res.get_json()["error"] == "forbidden_section"


@pytest.mark.parametrize("role", ["manager", "operator", "accountant", "viewer"])
def test_spare_parts_users_can_use_report(app, client, make_user, role):
    _login_spare_parts(client, make_user, f"rep_{role}", role)
    assert client.get(URL + "?stock=low").status_code == 200
