"""Pytest fixtures for FactoryStock.

Every test gets a fresh in-memory SQLite database (StaticPool so the single
shared connection keeps the same :memory: database) with CSRF disabled.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from sqlalchemy.pool import StaticPool

from main import create_app
from models import db, User, Zone, Item, Stock


@pytest.fixture
def app():
    test_config = {
        "TESTING": True,
        "SECRET_KEY": "test-secret-key-do-not-use-in-production",
        "WTF_CSRF_ENABLED": False,  # tests POST forms directly
        "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        "SQLALCHEMY_ENGINE_OPTIONS": {
            "connect_args": {"check_same_thread": False},
            "poolclass": StaticPool,  # one connection: :memory: persists
        },
    }
    return create_app(test_config)


@pytest.fixture(autouse=True)
def reset_login_rate_limiter():
    """Reset the module-level login rate limiter between tests."""
    from main import login_attempts, login_attempts_lock

    with login_attempts_lock:
        login_attempts.clear()


@pytest.fixture
def database(app):
    """Fresh in-memory database for each test (app context lives for the test)."""
    ctx = app.app_context()
    ctx.push()
    db.drop_all()
    db.create_all()
    yield db
    db.session.remove()
    ctx.pop()


@pytest.fixture
def client(app, database):
    return app.test_client()


def _make_user(database, username, role, password="UserPass123!"):
    user = User(username=username, role=role)
    assert user.set_password(password), "test password must satisfy policy"
    database.session.add(user)
    database.session.commit()
    return user


@pytest.fixture
def owner(database):
    return _make_user(database, "owner", "owner", "OwnerPass123!")


@pytest.fixture
def store_keeper(database):
    return _make_user(database, "sk", "store_keeper", "StorePass123!")


@pytest.fixture
def supervisor(database):
    return _make_user(database, "sup", "supervisor", "SupPass123!")


@pytest.fixture
def zones(database):
    database.session.add_all(
        [Zone(code="A-01", description="Rolls"), Zone(code="B-02", description="Sheets")]
    )
    database.session.commit()
    return zones


@pytest.fixture
def stock_factory(database, zones):
    def make(
        zone_code="A-01",
        material="PE",
        item_type="bag",
        width_inches=12.0,
        length_inches=8.0,
        micron_label="60",
        weight=2.5,
        printed=False,
    ):
        item = Item(
            item_type=item_type,
            material=material,
            width_inches=width_inches,
            length_inches=length_inches,
            micron_label=micron_label,
            is_printed=printed,
        )
        database.session.add(item)
        database.session.flush()
        record = Stock(
            item_id=item.id,
            zone_code=zone_code,
            quantity_pieces=1,
            quantity_kg=weight,
        )
        database.session.add(record)
        database.session.commit()
        return record

    return make


@pytest.fixture
def login(client):
    """Log a user in (CSRF is disabled in tests). Logs out any previous user."""

    def _login(username, password="UserPass123!"):
        client.get("/auth/logout")
        return client.post(
            "/auth/login", data={"username": username, "password": password}
        )

    return _login
