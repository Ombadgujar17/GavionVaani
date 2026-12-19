"""Tests for env-gated Firebase Auth, Firestore/JSON patient memory, and prescription endpoints."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.config as app_config
import app.main as main_mod
import app.patient_memory as memory_mod
from app.prompts import build_chat_system_instruction, build_live_system_instruction
from app.scheduler import book_slot
from app.voice_bridge import execute_guarded_live_tool

client = TestClient(main_mod.app)


@pytest.fixture(autouse=True)
def _isolated_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(app_config, "ENABLE_FIREBASE", False)
    monkeypatch.setattr(app_config, "DEMO_SEED_HISTORY", True)
    monkeypatch.setattr(app_config, "USER_HISTORY_PATH", tmp_path / "user_history.json")
    client.post("/reset")
    memory_mod.clear_local_history()
    yield
    client.post("/reset")
    memory_mod.clear_local_history()


def test_auth_config_and_demo_mode_fallback():
    cfg = client.get("/auth/config")
    assert cfg.status_code == 200
    data = cfg.json()
    assert data["enabled"] is False
    assert data["project_id"] == "geminisprints26pnq-4852"
    assert "web_api_key" in data
    assert "credentials" not in data

    # Default demo user when ENABLE_FIREBASE=false
    r_default = client.get("/my/appointments")
    assert r_default.status_code == 200
    d_default = r_default.json()
    assert d_default["user"]["uid"] == "demo_user_om"
    assert d_default["user"]["auth_mode"] == "demo"

    # Custom X-Demo-User header
    r_custom = client.get("/my/appointments", headers={"X-Demo-User": "patient_anita"})
    assert r_custom.status_code == 200
    assert r_custom.json()["user"]["uid"] == "patient_anita"


def test_seeded_two_month_old_visit_and_prescription_retrieval():
    resp = client.get("/my/appointments", headers={"X-Demo-User": "demo_user_om"})
    assert resp.status_code == 200
    appointments = resp.json()["appointments"]
    assert len(appointments) == 2

    # Sorted newest first: 2026-11-12 Deshmukh, then 2026-10-18 Meera Joshi
    nov = next(a for a in appointments if a["date"] == "2026-11-12")
    oct_visit = next(a for a in appointments if a["date"] == "2026-10-18")

    assert nov["doctor_name"] == "Dr. Sneha Deshmukh"
    assert nov["status"] == "COMPLETED"
    assert nov["prescription"]["diagnosis"] == "Mild Patellofemoral Strain"

    assert oct_visit["doctor_name"] == "Dr. Meera Joshi"
    assert oct_visit["status"] == "COMPLETED"
    assert "fever" in oct_visit["symptoms"].lower()
    assert oct_visit["prescription"]["diagnosis"] == "Acute Viral Fever"
    med_names = [m["name"] for m in oct_visit["prescription"]["medicines"]]
    assert any("Dolo 650" in m for m in med_names)


def test_chat_and_voice_booking_link_to_user_memory(monkeypatch):
    responses = [
        SimpleNamespace(
            id="int_mem_1",
            output_text=None,
            steps=[
                SimpleNamespace(
                    type="function_call",
                    id="c_m1",
                    name="book_slot",
                    arguments={
                        "provider_id": "doc_cardio_01",
                        "date": "2026-12-19",
                        "time": "12:30",
                        "patient_name": "Om Badgujar",
                        "age": 27,
                        "location": "Kothrud, Pune",
                        "phone": "9876543210",
                    },
                )
            ],
        ),
        SimpleNamespace(
            id="int_mem_2",
            output_text="Booked 12:30 with Dr. Kulkarni!",
            steps=[],
        ),
    ]
    fake_client = SimpleNamespace(
        interactions=SimpleNamespace(create=lambda **kw: responses.pop(0))
    )
    monkeypatch.setattr(main_mod, "get_genai_client", lambda: fake_client)

    r = client.post(
        "/chat",
        headers={"X-Demo-User": "demo_user_om"},
        json={"session_id": "mem_sess", "message": "Book 12:30"},
    )
    assert r.status_code == 200
    bid = r.json()["booking"]["booking_id"]

    # Also test voice tool callback linking
    voice_state = {
        "uid": "demo_user_om",
        "last_symptoms": "Sardi and cough",
        "caller_phone": None,
        "booking_id": None,
        "last_booking": None,
    }
    voice_res = execute_guarded_live_tool(
        "book_slot",
        {
            "provider_id": "doc_gen_01",
            "date": "2026-12-19",
            "time": "12:00",
            "patient_name": "Om Badgujar",
            "age": 27,
            "location": "Kothrud, Pune",
            "phone": "9876543210",
        },
        voice_state,
    )
    assert voice_res["ok"] is True

    # Both new bookings now appear in /my/appointments alongside the 2 seeded visits
    history = client.get("/my/appointments", headers={"X-Demo-User": "demo_user_om"}).json()["appointments"]
    ids = {a["booking_id"] for a in history}
    assert bid in ids
    assert voice_res["booking_id"] in ids
    assert len(history) == 4


def test_complete_visit_with_prescription_updates_booking_and_memory():
    booking = book_slot(
        provider_id="doc_gen_01",
        date="2026-12-19",
        time="09:30",
        patient_name="Om Badgujar",
        age=27,
        location="Kothrud, Pune",
        phone="9876543210",
    )
    assert booking["ok"] is True
    bid = booking["booking_id"]
    memory_mod.save_user_appointment("demo_user_om", booking, symptoms="Mild headache")

    client.post(f"/checkin/{bid}")

    rx_payload = {
        "diagnosis": "Tension Headache",
        "medicines": [
            {"name": "Saridon", "dosage": "1 tablet SOS", "duration": "2 days"}
        ],
        "advice": "Hydrate well and limit screen time.",
        "follow_up_date": "2026-12-26",
    }
    rx_resp = client.post(f"/bookings/{bid}/prescription", json=rx_payload)
    assert rx_resp.status_code == 200
    rx_data = rx_resp.json()
    assert rx_data["status"] == "COMPLETED"
    assert rx_data["booking"]["status"] == "COMPLETED"
    assert rx_data["booking"]["prescription"]["diagnosis"] == "Tension Headache"

    # Reflected in /my/appointments
    history = client.get("/my/appointments", headers={"X-Demo-User": "demo_user_om"}).json()["appointments"]
    updated = next(a for a in history if a["booking_id"] == bid)
    assert updated["status"] == "COMPLETED"
    assert updated["prescription"]["diagnosis"] == "Tension Headache"

    # Unknown booking returns 404
    missing = client.post("/bookings/GV-2026-0000/prescription", json=rx_payload)
    assert missing.status_code == 404


def test_memory_context_injected_into_prompts():
    ctx = memory_mod.build_memory_context("demo_user_om")
    assert "Dr. Meera Joshi" in ctx
    assert "Dolo 650" in ctx
    assert "Acute Viral Fever" in ctx

    chat_inst = build_chat_system_instruction(memory_context=ctx)
    live_inst = build_live_system_instruction(memory_context=ctx)
    for inst in (chat_inst, live_inst):
        assert "PATIENT VISIT MEMORY (GROUNDED)" in inst
        assert "Dr. Meera Joshi" in inst
        assert "Dolo 650" in inst


def test_ui_portals_contain_visits_drawer_and_prescription_modal():
    index_html = client.get("/book").text
    assert "Sign In / My Visits" in index_html
    assert "View Prescription" in index_html
    assert "/auth/config" in index_html
    assert "/my/appointments" in index_html

    client.post("/hospital/login", json={"username": "admin", "password": "admin"})
    hospital_html = client.get("/hospital").text
    assert "Complete & Add Prescription" in hospital_html
    assert "/prescription" in hospital_html


def test_firebase_enabled_without_json_key_uses_rest_lookup_and_local_fallback(monkeypatch):
    import httpx
    import app.firebase_auth as fb_auth_mod

    monkeypatch.setattr(app_config, "ENABLE_FIREBASE", True)
    monkeypatch.setattr(app_config, "FIREBASE_CREDENTIALS_PATH", "")
    monkeypatch.setattr(app_config, "FIREBASE_WEB_API_KEY", "AIzaFakeWebApiKey")
    monkeypatch.setattr(fb_auth_mod, "get_firebase_app", lambda: None)

    def _fake_post(url, json, timeout):
        assert "identitytoolkit.googleapis.com/v1/accounts:lookup?key=AIzaFakeWebApiKey" in url
        assert json["idToken"] == "valid_firebase_id_token"
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "users": [
                    {
                        "localId": "fb_uid_123",
                        "email": "om@example.com",
                        "displayName": "Om Badgujar",
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", _fake_post)

    # Simulate Firestore unavailable locally -> falls back to data/user_history.json
    class _BrokenFirestore:
        def collection(self, *args, **kwargs):
            raise RuntimeError("DefaultCredentialsError: no local ADC")

    monkeypatch.setattr(memory_mod, "_get_firestore_client", lambda: _BrokenFirestore())

    # Unauthenticated request is rejected with 401
    unauth = client.get("/my/appointments")
    assert unauth.status_code == 401

    # Authenticated Bearer token resolves via REST and returns seeded visits from local fallback
    resp = client.get(
        "/my/appointments",
        headers={"Authorization": "Bearer valid_firebase_id_token"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["user"]["uid"] == "fb_uid_123"
    assert data["user"]["auth_mode"] == "firebase"
    assert len(data["appointments"]) == 2


