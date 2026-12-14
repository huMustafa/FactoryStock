"""Stock in / stock out behaviour."""
from decimal import Decimal

import pytest


def _stock_in(client, login, store_keeper, overrides=None):
    login(store_keeper.username, "StorePass123!")
    data = {
        "type": "sheet",
        "material": "PE",
        "width": "20",
        "length": "",
        "micron": "60",
        "weight": "5.0",
        "printed": "off",
        "zone": "A-01",
    }
    if overrides:
        data.update(overrides)
    return client.post("/stock/in", data=data)


def test_stock_in_store_keeper(client, store_keeper, zones, stock_factory, login):
    before = client.get("/stock/").get_data(as_text=True)
    resp = _stock_in(client, login, store_keeper)
    assert resp.status_code == 302

    with client.application.app_context():
        from models import Stock, Transaction

        rows = Stock.query.all()
        assert len(rows) == 1
        assert rows[0].quantity_pieces == 1
        assert rows[0].quantity_kg == Decimal("5.0")
        assert rows[0].zone_code == "A-01"
        txs = Transaction.query.filter_by(transaction_type="IN").all()
        assert len(txs) == 1
        assert txs[0].zone_code == "A-01"


def test_stock_in_is_one_piece_per_record_no_merging(client, store_keeper, zones, login):
    login(store_keeper.username, "StorePass123!")
    _stock_in(client, login, store_keeper)
    _stock_in(client, login, store_keeper, overrides={"weight": "7.0"})

    with client.application.app_context():
        from models import Stock

        rows = Stock.query.filter_by(zone_code="A-01").all()
        assert len(rows) == 2
        assert [r.quantity_kg for r in rows] == [Decimal("5.0"), Decimal("7.0")]


def test_stock_in_role_permissions(client, owner, supervisor, login):
    for user in (owner, supervisor):
        login(user.username, "UserPass123!")
        resp = client.post("/stock/in", data={
            "type": "sheet", "material": "PE", "width": "20", "length": "",
            "micron": "60", "weight": "5.0", "zone": "A-01",
        })
        assert resp.status_code == 302
        with client.application.app_context():
            from models import Stock

            assert Stock.query.count() == 0


def test_stock_in_validation_creates_nothing(client, store_keeper, zones, login):
    login(store_keeper.username, "StorePass123!")
    bad_micron = dict(type="sheet", material="PE", width="20", length="",
                      micron="9", weight="5.0", zone="A-01")  # sheet < 10
    resp = client.post("/stock/in", data=bad_micron)
    assert resp.status_code == 200
    assert b"Sheet micron must be at least 10" in resp.data

    bad_weight = dict(type="roll", material="PE", width="20", length="",
                      micron="40/80", weight="99.0", zone="A-01")  # > 60 kg
    resp = client.post("/stock/in", data=bad_weight)
    assert resp.status_code == 200
    assert b"Weight per piece cannot exceed 60 kg" in resp.data

    with client.application.app_context():
        from models import Stock

        assert Stock.query.count() == 0


def test_stock_out_deductions(client, store_keeper, zones, stock_factory, login):
    s1 = stock_factory(weight=10.0)
    s2 = stock_factory(weight=20.0)
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/stock/out/{s1.item_id}",
        data={"notes": "Handed to Mr. Ahmed", "stock_id": [str(s1.id)]},
    )
    assert resp.status_code == 302

    with client.application.app_context():
        from models import Stock, Transaction

        remaining = Stock.query.get(s1.id)
        assert remaining.quantity_pieces == 0
        assert remaining.quantity_kg == 0
        untouched = Stock.query.get(s2.id)
        assert untouched.quantity_pieces == 1
        txs = Transaction.query.filter_by(transaction_type="OUT").all()
        assert len(txs) == 1
        assert txs[0].quantity_pieces == 1
        assert txs[0].quantity_kg == Decimal("10.0")


def test_stock_out_receiver_required(client, store_keeper, zones, stock_factory, login):
    s = stock_factory()
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/stock/out/{s.item_id}",
        data={"notes": "", "stock_id": [str(s.id)]},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Receiver name is required" in resp.data

    with client.application.app_context():
        from models import Stock

        assert Stock.query.get(s.id).quantity_pieces == 1


def test_stock_out_ignores_foreign_stock_ids(client, store_keeper, zones, stock_factory, login):
    s_a = stock_factory(zone_code="A-01")
    s_b = stock_factory(zone_code="A-01")  # different item id
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/stock/out/{s_a.item_id}",
        data={"notes": "Handed to Mr. Ahmed", "stock_id": [str(s_b.id)]},
    )
    assert resp.status_code == 302

    with client.application.app_context():
        from models import Stock

        assert Stock.query.get(s_b.id).quantity_pieces == 1


def test_stock_in_preselects_zone(client, store_keeper, zones, login):
    login(store_keeper.username, "StorePass123!")
    resp = client.get("/stock/in?zone=B-02")
    assert resp.status_code == 200
    assert b'value="B-02" selected' in resp.data


def _stock_in_full(client, login, store_keeper, next_url=None):
    login(store_keeper.username, "StorePass123!")
    url = "/stock/in" + (f"?next={next_url}" if next_url else "")
    return client.post(
        url,
        data={
            "type": "sheet",
            "material": "PE",
            "width": "20",
            "length": "",
            "micron": "60",
            "weight": "5.0",
            "printed": "off",
            "zone": "A-01",
        },
        follow_redirects=False,
    )


def test_stock_in_redirects_to_safe_next(client, store_keeper, zones, login):
    resp = _stock_in_full(client, login, store_keeper, next_url="/stock/usage-report")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/stock/usage-report")


def test_stock_in_ignores_external_next(client, store_keeper, zones, login):
    resp = _stock_in_full(client, login, store_keeper, next_url="https://evil.com/")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/stock/")


def test_stock_in_ignores_double_slash_next(client, store_keeper, zones, login):
    resp = _stock_in_full(client, login, store_keeper, next_url="//evil.com/")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/stock/")


def test_stock_in_owner_with_audit_param(client, owner, zones, login):
    # Owner may access stock_in only when coming from zone audit (?audit=1)
    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/in?audit=1")
    assert resp.status_code == 200
    assert b"Stock In" in resp.data


def test_stock_in_owner_without_audit_param_rejected(client, owner, zones, login):
    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/in", follow_redirects=True)
    assert resp.status_code == 200
    assert b"Unauthorized access" in resp.data


def test_stock_in_store_keeper_with_and_without_audit_param(client, store_keeper, zones, login):
    login(store_keeper.username, "StorePass123!")
    assert client.get("/stock/in").status_code == 200
    assert client.get("/stock/in?audit=1").status_code == 200


def test_stock_in_owner_post_with_audit_param(client, owner, zones, login, stock_factory):
    login(owner.username, "OwnerPass123!")
    before = Stock.query.count() if False else None
    resp = client.post(
        "/stock/in?audit=1&next=/stock/zone-audit/zone/A-01",
        data={
            "type": "sheet",
            "material": "PE",
            "width": "20",
            "length": "",
            "micron": "60",
            "weight": "5.0",
            "printed": "off",
            "zone": "A-01",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/stock/zone-audit/zone/A-01")

    with client.application.app_context():
        from models import Stock, Transaction

        new_stock = Stock.query.filter_by(zone_code="A-01").order_by(Stock.id.desc()).first()
        assert new_stock is not None
        assert new_stock.quantity_pieces == 1
        assert new_stock.quantity_kg == 5.0
        txs = Transaction.query.filter_by(transaction_type="IN").all()
        assert len(txs) >= 1


def test_stock_in_audit_creates_checked_entry(client, owner, zones, login):
    # Start an open audit for zone A-01
    login(owner.username, "OwnerPass123!")
    client.get("/stock/zone-audit/zone/A-01")

    with client.application.app_context():
        from models import ZoneAudit

        audit = ZoneAudit.query.filter_by(zone_code="A-01", status="open").first()
        assert audit is not None

    # Tick an existing item first (there are none yet in A-01, so skip ticking;
    # the new audited item should come back auto-checked)

    # Stock in a new item via the audit flow
    resp = client.post(
        "/stock/in?audit=1&zone=A-01&next=/stock/zone-audit/zone/A-01",
        data={
            "type": "sheet",
            "material": "PE",
            "width": "20",
            "length": "",
            "micron": "60",
            "weight": "5.0",
            "printed": "off",
            "zone": "A-01",
            "audit": "1",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/stock/zone-audit/zone/A-01")

    # Return to the audit session page and verify the new item is auto-checked
    resp = client.get("/stock/zone-audit/zone/A-01")
    assert resp.status_code == 200
    assert b'checked' in resp.data

    with client.application.app_context():
        from models import Stock, ZoneAuditEntry

        new_stock = (
            Stock.query.filter_by(zone_code="A-01", quantity_kg=5.0)
            .order_by(Stock.id.desc())
            .first()
        )
        assert new_stock is not None
        assert new_stock.quantity_pieces == 1
        assert new_stock.quantity_kg == 5.0

        entry = ZoneAuditEntry.query.filter_by(stock_id=new_stock.id).first()
        assert entry is not None
        assert entry.checked is True
        assert entry.result == "VERIFIED"


def test_direct_usage_valid(client, store_keeper, stock_factory, login):
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        "/stock/direct-usage",
        data={
            "type": "roll",
            "material": "PE",
            "width": "40",
            "length": "",
            "micron": "40/80",
            "weight": "20.0",
            "printed": "off",
            "given_to": "Mr. Ahmed",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 302

    with client.application.app_context():
        from models import Transaction

        txs = Transaction.query.filter_by(transaction_type="DIRECT_USAGE").all()
        assert len(txs) == 1
        assert txs[0].quantity_pieces == 1
        assert txs[0].quantity_kg == 20.0
        assert txs[0].given_to == "Mr. Ahmed"


def test_direct_usage_invalid_micron(client, store_keeper, stock_factory, login):
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        "/stock/direct-usage",
        data={
            "type": "roll",
            "material": "PE",
            "width": "40",
            "length": "",
            "micron": "40/90",
            "weight": "20.0",
            "printed": "off",
            "given_to": "Mr. Ahmed",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Second value must be exactly double" in resp.data

    with client.application.app_context():
        from models import Transaction

        txs = Transaction.query.filter_by(transaction_type="DIRECT_USAGE").all()
        assert len(txs) == 0
