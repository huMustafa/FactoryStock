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
