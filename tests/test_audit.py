"""Zone-wise stock audit: service logic and HTTP routes."""
import json

import pytest

from models import Item, Stock, Transaction, ZoneAuditEntry


def _start(client, login, owner, zone_code="A-01"):
    login(owner.username, "OwnerPass123!")
    return client.get(f"/stock/zone-audit/zone/{zone_code}")


def _open_audit_ids(client, login, owner, zone_code="A-01"):
    resp = _start(client, login, owner, zone_code)
    assert resp.status_code == 200
    with client.application.app_context():
        from models import ZoneAudit, ZoneAuditEntry

        audit = ZoneAudit.query.filter_by(zone_code=zone_code, status="open").first()
        entries = (
            ZoneAuditEntry.query.filter_by(audit_id=audit.id)
            .order_by(ZoneAuditEntry.id.asc())
            .all()
        )
    return audit, entries


def test_audit_endpoints_owner_only(client, store_keeper, zones, stock_factory, login):
    login(store_keeper.username, "StorePass123!")
    stock_factory()
    for path, method, data in [
        ("/stock/zone-audit", "get", None),
        ("/stock/zone-audit/history", "get", None),
        ("/stock/zone-audit/zone/A-01", "get", None),
        ("/stock/zone-audit/zone/A-01/review", "get", None),
        ("/stock/zone-audit/zone/A-01/tick", "post", {"entry_id": 1, "checked": True}),
        ("/stock/zone-audit/zone/A-01/finish", "post", None),
        ("/stock/zone-audit/zone/A-01/cancel", "post", None),
    ]:
        if method == "get":
            resp = client.get(path)
        else:
            resp = client.post(
                path,
                data=json.dumps(data) if data else "",
                content_type="application/json",
            )
        assert resp.status_code == 302, (path, method, resp.status_code)


def test_audit_start_and_resume(client, login, owner, zones, stock_factory):
    stock_factory(zone_code="A-01", weight=2.5)
    stock_factory(zone_code="B-02", weight=3.0)

    audit, entries = _open_audit_ids(client, login, owner, "A-01")
    assert audit.status == "open"
    assert audit.total_records == 1
    assert len(entries) == 1
    assert entries[0].result == "PENDING"
    assert entries[0].checked is False

    # starting again resumes the same audit (same entries, no duplicates)
    resp = client.get("/stock/zone-audit/zone/A-01")
    assert resp.status_code == 200
    with client.application.app_context():
        from models import ZoneAuditEntry

        assert (
            ZoneAuditEntry.query.filter_by(audit_id=audit.id).count() == 1
        )

    # other zone gets its own audit
    audit_b, entries_b = _open_audit_ids(client, login, owner, "B-02")
    assert audit_b.id != audit.id
    assert len(entries_b) == 1


def test_audit_tick_ajax(client, login, owner, zones, stock_factory):
    stock_factory(zone_code="A-01", weight=2.5)
    audit, entries = _open_audit_ids(client, login, owner, "A-01")
    entry_id = entries[0].id

    resp = client.post(
        f"/stock/zone-audit/zone/A-01/tick",
        data=json.dumps({"entry_id": entry_id, "checked": True}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["ok"] is True and body["checked"] is True
    assert body["result"] == "VERIFIED"

    # untick again
    resp = client.post(
        f"/stock/zone-audit/zone/A-01/tick",
        data=json.dumps({"entry_id": entry_id, "checked": False}),
        content_type="application/json",
    )
    body = resp.get_json()
    assert body["checked"] is False and body["result"] == "PENDING"

    # garbage payload
    resp = client.post(
        f"/stock/zone-audit/zone/A-01/tick",
        data=json.dumps({"entry_id": "nope"}),
        content_type="application/json",
    )
    assert resp.status_code == 400


def test_audit_finish_removes_only_unticked(
    client, login, owner, zones, stock_factory
):
    s_keep = stock_factory(zone_code="A-01", weight=2.5)  # will be ticked
    s_remove = stock_factory(zone_code="A-01", weight=3.0)  # unticked -> removed
    stock_factory(zone_code="B-02", weight=9.0)  # other zone untouched

    audit, entries = _open_audit_ids(client, login, owner, "A-01")
    keep_id = entries[0].id
    remove_id = entries[1].id

    client.post(
        f"/stock/zone-audit/zone/A-01/tick",
        data=json.dumps({"entry_id": keep_id, "checked": True}),
        content_type="application/json",
    )

    resp = client.post(
        "/stock/zone-audit/zone/A-01/finish", follow_redirects=True
    )
    assert resp.status_code == 200
    assert b"Zone audit finished" in resp.data
    assert b"Removed 1 wrong entry" in resp.data

    with client.application.app_context():
        from models import ZoneAudit

        audit = ZoneAudit.query.first()
        assert audit.status == "finished"
        assert audit.removed_count == 1
        assert audit.verified_count == 1

        assert Stock.query.get(s_keep.id).quantity_pieces == 1
        assert Stock.query.get(s_remove.id).quantity_pieces == 0
        assert Stock.query.filter_by(zone_code="B-02").first().quantity_pieces == 1

        txs = Transaction.query.filter_by(transaction_type="AUDIT_REMOVE").all()
        assert len(txs) == 1
        assert "Zone Audit #" in txs[0].notes and "A-01" in txs[0].notes


def test_audit_finish_zero_unticked(client, login, owner, zones, stock_factory):
    stock_factory(zone_code="A-01", weight=2.5)
    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/zone-audit/zone/A-01")
    assert resp.status_code == 200

    with client.application.app_context():
        from models import ZoneAudit, ZoneAuditEntry

        audit = ZoneAudit.query.filter_by(zone_code="A-01", status="open").first()
        entry = ZoneAuditEntry.query.filter_by(audit_id=audit.id).first()

    # tick the only entry so nothing is left to remove on finish
    client.post(
        f"/stock/zone-audit/zone/A-01/tick",
        data=json.dumps({"entry_id": entry.id, "checked": True}),
        content_type="application/json",
    )

    resp = client.post("/stock/zone-audit/zone/A-01/finish", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Zone audit finished" in resp.data

    with client.application.app_context():
        from models import ZoneAudit, Stock, Transaction

        audit = ZoneAudit.query.first()
        assert audit.status == "finished"
        assert audit.removed_count == 0
        assert audit.verified_count == 1
        # nothing removed: stock untouched
        assert Stock.query.filter_by(zone_code="A-01").count() == 1
        assert Stock.query.first().quantity_pieces == 1
        # no removal transactions written
        assert Transaction.query.filter_by(transaction_type="AUDIT_REMOVE").count() == 0


def test_audit_double_finish_blocked(client, login, owner, zones, stock_factory):
    stock_factory(zone_code="A-01", weight=1.0)
    _open_audit_ids(client, login, owner, "A-01")
    client.post("/stock/zone-audit/zone/A-01/finish")
    resp = client.post("/stock/zone-audit/zone/A-01/finish", follow_redirects=True)
    assert resp.status_code == 200
    assert b"No open audit for this zone" in resp.data

    with client.application.app_context():
        from models import ZoneAudit, Transaction

        assert ZoneAudit.query.first().status == "finished"
        assert Transaction.query.filter_by(transaction_type="AUDIT_REMOVE").count() == 1


def test_audit_cancel_changes_nothing(client, login, owner, zones, stock_factory):
    s = stock_factory(zone_code="A-01", weight=4.0)
    _open_audit_ids(client, login, owner, "A-01")

    resp = client.post("/stock/zone-audit/zone/A-01/cancel", follow_redirects=True)
    assert resp.status_code == 200
    assert b"No stock was changed" in resp.data

    with client.application.app_context():
        from models import ZoneAudit, Stock

        assert ZoneAudit.query.first().status == "cancelled"
        assert Stock.query.get(s.id).quantity_pieces == 1
        # nothing was added or removed
        assert Stock.query.filter_by(zone_code="A-01").count() == 1


def test_audit_changes_during_audit(client, login, owner, store_keeper, zones, stock_factory):
    s_old = stock_factory(zone_code="A-01", weight=1.0)
    _open_audit_ids(client, login, owner, "A-01")

    # stock arrives mid-audit
    stock_factory(zone_code="A-01", weight=5.0, micron_label="70")
    # and one record gets stocked out meanwhile (via the real stock-out flow)
    login(store_keeper.username, "StorePass123!")
    client.post(
        f"/stock/out/{s_old.item_id}",
        data={"notes": "Handed to Mr. Ahmed", "stock_id": [str(s_old.id)]},
    )

    # back to the owner for the review and finish
    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/zone-audit/zone/A-01/review")
    assert resp.status_code == 200
    assert b"New stock was added to this zone after the audit started" in resp.data

    resp = client.post("/stock/zone-audit/zone/A-01/finish", follow_redirects=True)
    assert resp.status_code == 200
    assert b"already out" in resp.data.lower() or b"Already out" in resp.data

    with client.application.app_context():
        from models import Stock, Transaction, ZoneAuditEntry

        assert Stock.query.get(s_old.id).quantity_pieces == 0
        new_stock = Stock.query.filter(Stock.quantity_kg == 5.0).first()
        assert new_stock.quantity_pieces == 1  # added after start, not touched
        txs = Transaction.query.filter_by(transaction_type="AUDIT_REMOVE").all()
        assert len(txs) == 0  # s_old already out, nothing else to remove
        entry = (
            ZoneAuditEntry.query.filter_by(stock_id=s_old.id).first()
        )
        assert entry.result == "ALREADY_OUT"


def test_audit_full_history(client, login, owner, zones, stock_factory):
    stock_factory(zone_code="A-01", weight=1.0)
    _open_audit_ids(client, login, owner, "A-01")
    client.post("/stock/zone-audit/zone/A-01/finish")

    resp = client.get("/stock/zone-audit/history")
    assert resp.status_code == 200
    assert b"A-01" in resp.data and b"Finished" in resp.data

    with client.application.app_context():
        from models import ZoneAudit

        audit_id = ZoneAudit.query.first().id
    resp = client.get(f"/stock/zone-audit/{audit_id}")
    assert resp.status_code == 200


def test_zone_audit_session_forms_have_csrf_token(client, owner, zones, stock_factory, login):
    """Every POST form on the zone audit session page must carry a CSRF token."""
    login(owner.username, "OwnerPass123!")
    stock_factory(zone_code="A-01", weight=2.5)
    resp = client.get("/stock/zone-audit/zone/A-01")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    import re

    form_blocks = re.findall(
        r'<form[^>]*method="POST"[^>]*>.*?</form>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    assert form_blocks, "expected at least one POST form on the session page"
    for block in form_blocks:
        assert 'name="csrf_token"' in block, (
            "POST form missing CSRF token: " + block[:120].replace("\n", " ")
        )
