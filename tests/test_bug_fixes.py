"""Regression tests for the 6 voice/UI bug fixes."""

from fastapi.testclient import TestClient

import app.main as main_mod
from app.prompts import build_chat_system_instruction, build_live_system_instruction
from app.scheduler import (
    get_date_info,
    recommend_by_symptoms,
    reset_scheduler,
    summarize_day_buckets,
    validate_phone_number,
)
from app.voice_bridge import execute_guarded_live_tool

client = TestClient(main_mod.app)


def setup_function():
    reset_scheduler()


def teardown_function():
    reset_scheduler()


def test_1_exact_weekday_and_date_grounding():
    # 2026-12-19 is Saturday; day after tomorrow (परवा) 2026-12-21 is Monday
    sat = get_date_info("2026-12-19")
    mon = get_date_info("2026-12-21")
    assert sat["weekday"] == "Saturday"
    assert sat["weekday_mr"] == "शनिवार"
    assert mon["weekday"] == "Monday"
    assert mon["weekday_mr"] == "सोमवार"

    summary = summarize_day_buckets("doc_gen_01", "2026-12-19")
    assert summary["weekday"] == "Saturday"
    assert summary["weekday_mr"] == "शनिवार"

    live_inst = build_live_system_instruction("Sahyadri Multi-Specialty Hospital, Pune", "2026-12-19")
    chat_inst = build_chat_system_instruction("Sahyadri Multi-Specialty Hospital, Pune", "2026-12-19")
    for inst in (live_inst, chat_inst):
        assert "2026-12-19 (Saturday" in inst
        assert "2026-12-20 (Sunday" in inst
        assert "2026-12-21 (Monday" in inst


def test_2_grounded_slot_narration_fields():
    summary = summarize_day_buckets("doc_cardio_01", "2026-12-19")
    assert summary["open_slots"] == {"morning": [], "noon": ["12:30"], "evening": []}
    assert summary["booked_slots"] == {
        "morning": ["10:00", "11:00"],
        "noon": [],
        "evening": ["16:00", "17:30"],
    }
    assert summary["full_buckets"] == ["morning", "evening"]
    assert summary["total_open"] == 1


def test_3_provider_devanagari_and_fuzzy_alias_resolution():
    for query in ("मीरा जोशी", "Dr. Meera Joshi", "joshi", "Meera"):
        res = summarize_day_buckets(query, "2026-12-19")
        assert res["ok"] is True
        assert res["provider_id"] == "doc_gen_01"
        assert res["provider_name"] == "Dr. Meera Joshi"

    rec = recommend_by_symptoms("मीरा जोशी", "2026-12-19")
    assert rec["ok"] is True
    assert rec["top_recommendation"]["provider_id"] == "doc_gen_01"


def test_4_immediate_phone_validation_rejects_9_and_18_digits():
    bad_9 = validate_phone_number("987654321")
    assert bad_9["valid"] is False
    assert bad_9["digit_count"] == 9

    bad_18 = validate_phone_number("987654321098765432")
    assert bad_18["valid"] is False
    assert bad_18["digit_count"] == 18

    ok_10 = validate_phone_number("+91 98765-43210")
    assert ok_10["valid"] is True
    assert ok_10["normalized_phone"] == "9876543210"

    # Also works via guarded live tool callback
    state = {"caller_phone": None, "booking_id": None, "last_booking": None}
    live_bad = execute_guarded_live_tool("validate_phone_number", {"phone": "123456789"}, state)
    assert live_bad["valid"] is False
    assert state["caller_phone"] is None

    live_ok = execute_guarded_live_tool("validate_phone_number", {"phone": "+91 98765 43210"}, state)
    assert live_ok["valid"] is True
    assert state["caller_phone"] == "9876543210"


def test_5_feminine_persona_and_language_continuation_instructions():
    inst = build_live_system_instruction()
    assert "सुचवते" in inst
    assert "Never use masculine verb forms" in inst
    assert "stay in the caller's language" in inst


def test_6_index_html_transcript_buffering_and_confirmed_booking_gating():
    html = client.get("/book").text
    assert "appendAssistantChunk" in html
    assert "flushAssistantTurn" in html
    assert 'toolResult.status !== "CONFIRMED"' in html
    assert 'booking.status !== "CONFIRMED"' in html


def test_7_caller_language_lock_and_reply_language_in_tool_responses():
    from app.voice_bridge import detect_caller_language

    assert detect_caller_language("I have a fever since morning", "hi") == "en"
    assert detect_caller_language("I don't understand Hindi, please speak in English", "hi") == "en"
    assert detect_caller_language("Mala Dr. Kulkarni chi appointment havi aahe", "en") == "minglish"

    call_state = {"current_language": "en", "caller_phone": None, "booking_id": None, "last_booking": None}
    res = execute_guarded_live_tool(
        "summarize_day_buckets",
        {"provider_id": "doc_gen_01", "date": "2026-12-19"},
        call_state,
    )
    assert res["reply_language"] == "en"

    # Explicit override back to English
    call_state["current_language"] = detect_caller_language("Speak in English please", "mr")
    res2 = execute_guarded_live_tool(
        "negotiate_slot",
        {"provider_id": "doc_cardio_01", "date": "2026-12-19"},
        call_state,
    )
    assert res2["reply_language"] == "en"


def test_8_no_robotic_disclaimers_and_emergency_red_flags():
    inst = build_live_system_instruction()
    assert "Never use robotic AI/legal disclaimers" in inst
    assert "sudden blindness" in inst
    assert "leg weakness" in inst
    assert "108" in inst

    em = recommend_by_symptoms("My father has sudden blindness and leg weakness", "2026-12-19")
    assert em["ok"] is True
    assert em["emergency_flag"] is True


def test_9_never_conflate_radiology_scans_with_specialist_doctors():
    rec = recommend_by_symptoms("I need to consult a neurologist for migraines", "2026-12-19")
    assert rec["ok"] is True
    assert rec["specialist_available"] is False
    assert rec["unavailable_specialty"] == "neurologist"
    # MRI/CT scan must NOT be returned as a silent doctor replacement
    assert all(c["provider_type"] == "doctor" for c in rec["recommendations"])

    inst = build_live_system_instruction()
    assert "Never conflate radiology scans with doctor consultations" in inst

