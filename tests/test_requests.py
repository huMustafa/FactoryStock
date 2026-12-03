"""Request lifecycle: supervisor creates, store keeper fulfils/cancels."""
from decimal import Decimal

import pytest

from models import Item, Request, Stock, Transaction, User


def _make_item(database, item_type="sheet", material="PE", width=20.0, micron="60"):
    item = Item(
        item_type=item_type,
        material=material,
        width_inches=width,
        length_inches=None,
        micron_label=micron,
        is_printed=False,
    )
    database.session.add(item)
    database.session.commit()
    return item


def test_supervisor_creates_request(client, supervisor, zones, stock_factory, login):
    s = stock_factory(weight=10.0)
    login(supervisor.username, "SupPass123!")
    resp = client.post(
        "/requests/new",
        data={"item_id": str(s.item_id), "quantity": "2", "notes": "Please send"},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with client.application.app_context():
        req = Request.query.first()
        assert req is not None
        assert req.requested_by == supervisor.id
        assert req.status == "pending"


def test_store_keeper_cannot_create_request(client, store_keeper, stock_factory, login):
    s = stock_factory()
    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        "/requests/new", data={"item_id": str(s.item_id), "quantity": "1"}
    )
    assert resp.status_code == 302


def test_store_keeper_fulfills_request(client, supervisor, store_keeper, zones, stock_factory, login):
    s = stock_factory(weight=10.0)
    login(supervisor.username, "SupPass123!")
    client.post(
        "/requests/new",
        data={"item_id": str(s.item_id), "quantity": "1", "notes": "x"},
    )

    with client.application.app_context():
        req = Request.query.first()

    login(store_keeper.username, "StorePass123!")
    resp = client.get(f"/requests/{req.id}/fulfill")
    assert resp.status_code == 200

    resp = client.post(
        f"/requests/{req.id}/fulfill",
        data={"receiver_name": "Mr. Ahmed", "stock_id": [str(s.id)]},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"fulfilled successfully" in resp.data

    with client.application.app_context():
        req = Request.query.get(req.id)
        assert req.status == "completed"
        remaining = Stock.query.get(s.id)
        assert remaining.quantity_pieces == 0
        txs = Transaction.query.filter_by(transaction_type="OUT").all()
        assert len(txs) == 1
        assert txs[0].quantity_kg == Decimal("10.0")


def test_fulfill_requires_receiver_name(client, supervisor, store_keeper, stock_factory, login):
    s = stock_factory()
    login(supervisor.username, "SupPass123!")
    client.post("/requests/new", data={"item_id": str(s.item_id), "quantity": "1"})

    with client.application.app_context():
        req = Request.query.first()

    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/requests/{req.id}/fulfill",
        data={"receiver_name": "", "stock_id": [str(s.id)]},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Receiver name is required" in resp.data


def test_insufficient_stock(client, supervisor, store_keeper, stock_factory, login):
    stock_factory(weight=1.0, micron_label="60")  # one piece of item A
    # item B: distinct specs so it is a different item with exactly 1 piece
    s = stock_factory(weight=1.0, micron_label="70")
    login(supervisor.username, "SupPass123!")
    client.post(
        "/requests/new",
        data={"item_id": str(s.item_id), "quantity": "2", "notes": "x"},
    )
    login(store_keeper.username, "StorePass123!")
    with client.application.app_context():
        req = Request.query.order_by(Request.id.desc()).first()
    resp = client.post(
        f"/requests/{req.id}/fulfill",
        data={"receiver_name": "Mr. Ahmed", "stock_id": [str(s.id)]},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Insufficient stock" in resp.data
    with client.application.app_context():
        assert Request.query.get(req.id).status == "pending"


def test_cancel_transitions(client, supervisor, store_keeper, zones, stock_factory, login):
    s = stock_factory(weight=10.0)
    login(supervisor.username, "SupPass123!")
    client.post(
        "/requests/new", data={"item_id": str(s.item_id), "quantity": "1", "notes": "x"}
    )
    with client.application.app_context():
        req = Request.query.first()

    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/requests/{req.id}/cancel",
        data={"cancel_reason": "Out of stock"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"cancelled successfully" in resp.data
    with client.application.app_context():
        assert Request.query.get(req.id).status == "cancelled"

    resp = client.post(
        f"/requests/{req.id}/cancel",
        data={"cancel_reason": "again"},
        follow_redirects=True,
    )
    assert b"Can only cancel pending requests" in resp.data


def test_cancel_requires_reason(client, supervisor, store_keeper, stock_factory, login):
    s = stock_factory()
    login(supervisor.username, "SupPass123!")
    client.post(
        "/requests/new", data={"item_id": str(s.item_id), "quantity": "1", "notes": "x"}
    )
    with client.application.app_context():
        req = Request.query.first()

    login(store_keeper.username, "StorePass123!")
    resp = client.post(
        f"/requests/{req.id}/cancel",
        data={"cancel_reason": ""},
        follow_redirects=True,
    )
    assert b"Cancellation reason is required" in resp.data


def test_supervisor_sees_only_own_requests(client, supervisor, database, stock_factory, login):
    other = User(username="sup2", role="supervisor")
    other.set_password("SupPass123!")
    database.session.add(other)
    database.session.commit()

    s1 = stock_factory(weight=10.0)
    s2 = stock_factory(weight=10.0)

    login(supervisor.username, "SupPass123!")
    client.post(
        "/requests/new",
        data={"item_id": str(s1.item_id), "quantity": "1", "notes": "sup-one"},
    )

    # A second supervisor's request, created directly in the DB.
    req2 = Request(
        requested_by=other.id,
        item_id=s2.item_id,
        quantity_pieces_requested=1,
        notes="sup-two",
        status="pending",
    )
    database.session.add(req2)
    database.session.commit()

    resp = client.get("/requests/")
    assert b"sup-one" in resp.data
    assert b"sup-two" not in resp.data
