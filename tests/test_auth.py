"""Auth behaviour: login, logout, rate limiting, health check."""
import pytest


def test_login_success(client, owner, login):
    resp = login("owner", "OwnerPass123!")
    assert resp.status_code == 302
    resp = client.get("/stock/")
    assert resp.status_code == 200


def test_login_wrong_password(client, owner, login):
    resp = login("owner", "WrongPass123!")
    assert resp.status_code == 200
    assert b"Invalid username or password" in resp.data


def test_login_missing_fields(client, login):
    resp = login("owner", "")
    assert resp.status_code == 200
    assert b"Username and password are required" in resp.data


def test_inactive_user_cannot_login(client, database, login):
    from models import User

    user = User(username="inactive", role="store_keeper")
    assert user.set_password("UserPass123!")
    user.is_active = False
    database.session.add(user)
    database.session.commit()

    resp = login("inactive", "UserPass123!")
    assert resp.status_code == 200
    assert b"deactivated" in resp.data


def test_unauthenticated_redirects_to_login(client):
    resp = client.get("/stock/")
    assert resp.status_code == 302
    assert "/auth/login" in resp.headers["Location"]


def test_logout(client, owner, login):
    login("owner", "OwnerPass123!")
    resp = client.get("/auth/logout")
    assert resp.status_code == 302
    resp = client.get("/stock/")
    assert resp.status_code == 302


def test_login_rate_limiting(client, owner, login):
    # 5 failed attempts are allowed, the 6th is refused
    for _ in range(5):
        resp = login("owner", "WrongPass123!")
        assert resp.status_code == 200
    resp = login("owner", "WrongPass123!")
    assert resp.status_code == 429
    assert b"Too many login attempts" in resp.data


def test_health_check(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "healthy"
