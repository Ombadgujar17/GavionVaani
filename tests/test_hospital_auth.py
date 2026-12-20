"""Tests for 7-day persistent /hospital session login gate and portal link isolation."""

from fastapi.testclient import TestClient

import app.main as main_mod


def test_unauthenticated_hospital_redirects_to_login():
    c = TestClient(main_mod.app)
    resp = c.get("/hospital", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/hospital/login"

    login_page = c.get("/hospital/login")
    assert login_page.status_code == 200
    assert "Hospital Desk" in login_page.text


def test_wrong_password_returns_401():
    c = TestClient(main_mod.app)
    resp = c.post(
        "/hospital/login",
        json={"username": "admin", "password": "wrong_password"},
    )
    assert resp.status_code == 401
    assert resp.json()["ok"] is False


def test_valid_login_sets_7_day_cookie_and_unlocks_hospital():
    c = TestClient(main_mod.app)
    resp = c.post(
        "/hospital/login",
        json={"username": "admin", "password": "admin"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "redirect": "/hospital"}

    set_cookie = resp.headers.get("set-cookie", "")
    assert "hospital_session=" in set_cookie
    assert "Max-Age=604800" in set_cookie
    assert "HttpOnly" in set_cookie

    # Authenticated GET /hospital succeeds
    hosp = c.get("/hospital", follow_redirects=False)
    assert hosp.status_code == 200
    assert "Hospital Desk" in hosp.text
    assert "Log out" in hosp.text

    # Visiting /hospital/login while already authenticated redirects to /hospital
    already = c.get("/hospital/login", follow_redirects=False)
    assert already.status_code == 302
    assert already.headers["location"] == "/hospital"


def test_logout_clears_cookie_and_re_gates_hospital():
    c = TestClient(main_mod.app)
    c.post("/hospital/login", json={"username": "admin", "password": "admin"})
    assert c.get("/hospital", follow_redirects=False).status_code == 200

    out = c.post("/hospital/logout", follow_redirects=False)
    assert out.status_code == 302
    assert out.headers["location"] == "/hospital/login"

    after = c.get("/hospital", follow_redirects=False)
    assert after.status_code == 302
    assert after.headers["location"] == "/hospital/login"


def test_landing_book_and_hospital_navigation_isolated():
    c = TestClient(main_mod.app)
    c.post("/hospital/login", json={"username": "admin", "password": "admin"})

    home = c.get("/")
    assert home.status_code == 200
    assert 'href="/book"' in home.text
    assert 'href="/hospital/login"' in home.text
    assert "Hospital Desk" not in home.text

    book = c.get("/book")
    assert book.status_code == 200
    assert 'href="/"' in book.text
    assert "/hospital" not in book.text
    assert "Hospital Desk" not in book.text

    hosp = c.get("/hospital")
    assert hosp.status_code == 200
    assert "Patient Call" not in hosp.text
    assert 'href="/"' not in hosp.text
    assert 'href="/book"' not in hosp.text

