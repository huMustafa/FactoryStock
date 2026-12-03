"""Smoke tests: every page renders (200) for the roles allowed to see it."""
import pytest


def _get_all(client, login, user, paths, password="UserPass123!"):
    login(user.username, password)
    for path in paths:
        resp = client.get(path, follow_redirects=True)
        assert resp.status_code == 200, (user.username, path, resp.status_code)


OWNER_PATHS = [
    "/",
    "/stock/",
    "/stock/in",
    "/stock/direct-usage",
    "/stock/audit",
    "/stock/usage-report",
    "/requests/",
    "/settings/",
    "/stock/zone-audit",
    "/stock/zone-audit/history",
]

STOCK_KEEPER_PATHS = [
    "/",
    "/stock/",
    "/stock/in",
    "/stock/direct-usage",
    "/stock/audit",
    "/stock/usage-report",
    "/requests/",
]

SUPERVISOR_PATHS = [
    "/",
    "/stock/",
    "/requests/",
    "/stock/audit",
    "/stock/usage-report",
]


def test_owner_pages_render(client, owner, zones, stock_factory, login):
    stock_factory()
    _get_all(client, login, owner, OWNER_PATHS, "OwnerPass123!")


def test_store_keeper_pages_render(client, store_keeper, zones, stock_factory, login):
    stock_factory()
    _get_all(client, login, store_keeper, STOCK_KEEPER_PATHS, "StorePass123!")


def test_supervisor_pages_render(client, supervisor, zones, stock_factory, login):
    stock_factory()
    _get_all(client, login, supervisor, SUPERVISOR_PATHS, "SupPass123!")


def test_public_pages(client):
    assert client.get("/health").status_code == 200
    assert client.get("/auth/login").status_code == 200
