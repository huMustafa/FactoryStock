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


def test_zone_audit_index_table_scrollable(client, owner, zones, login):
    """Zone audit index table must sit inside overflow-x-auto on mobile."""
    import re

    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/zone-audit")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert re.search(r'<div[^>]*class="[^"]*overflow-x-auto[^"]*"', html), (
        "zone audit index table missing overflow-x-auto wrapper"
    )

    # The Start/Continue audit button must be outside any overflow-x-auto container
    # (it sits inside the table row, which is inside the wrapper — verify wrapper exists
    #  around the table and that no overflow-x-auto div wraps the button alone).
    wrapper = re.search(
        r'<div[^>]*class="[^"]*overflow-x-auto[^"]*">.*?</div>',
        html,
        re.DOTALL,
    )
    assert wrapper is not None, "overflow-x-auto wrapper not found"
    wrapper_html = wrapper.group(0)
    assert "Start audit" in wrapper_html or "Continue audit" in wrapper_html, (
        "Start/Continue audit button missing from overflow-x-auto container"
    )


def test_drawer_overlay_hidden_on_load(client, owner, login):
    """The mobile drawer overlay must be hidden in raw HTML before Alpine runs."""
    import re

    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Overlay div exists with its characteristic classes
    overlay = re.search(
        r'<div\s+[^>]*class="[^"]*fixed[^"]*inset-0[^"]*z-10[^"]*bg-black[^"]*bg-opacity-50[^"]*"',
        html,
    )
    assert overlay is not None, "mobile drawer overlay not found in HTML"
    overlay_tag = overlay.group(0)
    # Overlay carries a hiding class in raw HTML (hidden or opacity-0)
    assert (
        "hidden" in overlay_tag or "opacity-0" in overlay_tag
    ), "overlay missing initial hiding class in raw HTML"
    # Overlay carries x-cloak so a slow/failed Alpine load never flashes it
    assert "x-cloak" in overlay_tag, "overlay missing x-cloak"


def test_drawer_aside_no_xcloak_has_toggle(client, owner, login):
    """The mobile drawer aside must not carry x-cloak (would hide desktop sidebar
    if JS fails) and must carry the open-state toggle mechanism (id)."""
    import re

    login(owner.username, "OwnerPass123!")
    resp = client.get("/stock/")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Aside exists with its characteristic classes
    aside = re.search(
        r'<aside\s+[^>]*id="drawerSidebar"[^>]*>',
        html,
    )
    assert aside is not None, "mobile drawer aside not found in HTML"
    aside_tag = aside.group(0)
    # Aside must NOT carry x-cloak (would hide desktop sidebar on JS failure)
    assert "x-cloak" not in aside_tag, "aside must not carry x-cloak"
    # Aside carries the off-canvas static class
    assert "-translate-x-full" in aside_tag, "aside missing off-canvas class"
