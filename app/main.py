"""FastAPI entrypoint and text chat orchestrator for Gavion Vaani."""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import io
import json
import re
import secrets
import threading
import time
from typing import Any

import qrcode
from qrcode.image.pil import PilImage
from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from google import genai
from pydantic import BaseModel, Field

import app.config as app_config
from app.calendar_sync import build_ics_content, create_calendar_event
from app.config import BASE_DIR, GEMINI_API_KEY, GEMINI_CHAT_MODEL, HOSPITAL_NAME
from app.firebase_auth import get_current_user, resolve_optional_user
from app.guardrails import check_prompt_injection, sanitize_output
from app.notifier import send_booking_confirmation
from app.patient_memory import (
    build_memory_context,
    complete_visit_with_prescription,
    get_patient_history,
    save_user_appointment,
    update_appointment_status,
)
from app.prompts import build_chat_system_instruction
from app.scheduler import (
    book_slot,
    checkin_booking,
    complete_booking,
    get_booking,
    get_date_info,
    get_provider_day_schedule,
    get_rolling_week_dates,
    get_today_ist,
    list_bookings,
    list_providers,
    negotiate_slot,
    recommend_by_symptoms,
    reset_scheduler,
    scheduler,
    summarize_day_buckets,
    validate_phone_number,
)
from app.voice_bridge import (
    BrowserWebSocketChannel,
    TelephonyChannel,
    run_voice_bridge,
)

app = FastAPI(title="Gavion Vaani", description=HOSPITAL_NAME)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# In-memory session store (cleared on POST /reset)
_SESSIONS_LOCK = threading.RLock()
SESSIONS: dict[str, dict[str, Any]] = {}

# Tool declarations for Gemini Interactions API
CHAT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "summarize_day_buckets",
        "description": (
            "Return morning (<12:00), noon (12:00-14:30), and evening (>15:00) "
            "slot availability for a doctor or radiology modality on a given date."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "provider_id": {
                    "type": "string",
                    "description": "Provider ID (e.g. doc_cardio_01, rad_mri_01) or provider name/alias.",
                },
                "date": {
                    "type": "string",
                    "description": "Date in YYYY-MM-DD format (e.g. 2026-12-19).",
                },
            },
            "required": ["provider_id", "date"],
        },
    },
    {
        "type": "function",
        "name": "negotiate_slot",
        "description": (
            "Negotiate the best open slot on the requested day first across morning/noon/evening buckets; "
            "spill over to the next day only when all three buckets on the requested day are full."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "provider_id": {
                    "type": "string",
                    "description": "Provider ID or name/alias.",
                },
                "date": {
                    "type": "string",
                    "description": "Requested date in YYYY-MM-DD format.",
                },
                "preferred_window": {
                    "type": "string",
                    "description": "Optional preferred window: morning, noon, or evening.",
                },
            },
            "required": ["provider_id", "date"],
        },
    },
    {
        "type": "function",
        "name": "recommend_by_symptoms",
        "description": (
            "Match everyday Marathi, Hindi, English, Hinglish, or Minglish symptoms against "
            "doctors and radiology modalities and return ranked recommendations with live slot buckets."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "symptoms_text": {
                    "type": "string",
                    "description": "Caller's symptom description in their own words.",
                },
                "preferred_date": {
                    "type": "string",
                    "description": "Preferred date in YYYY-MM-DD format (defaults to demo today).",
                },
            },
            "required": ["symptoms_text"],
        },
    },
    {
        "type": "function",
        "name": "validate_phone_number",
        "description": (
            "Immediately validate an Indian 10-digit mobile number (stripping +91, spaces, dashes) "
            "as soon as the caller provides it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "phone": {"type": "string", "description": "Phone number spoken by the caller."}
            },
            "required": ["phone"],
        },
    },
    {
        "type": "function",
        "name": "book_slot",
        "description": (
            "Validate patient intake (full name, age 1-120, location, 10-digit Indian mobile number) "
            "and atomically book an open appointment slot."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "provider_id": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD"},
                "time": {"type": "string", "description": "24-hour HH:MM slot time (e.g. 12:30)"},
                "patient_name": {"type": "string"},
                "age": {"type": "integer"},
                "location": {"type": "string"},
                "phone": {"type": "string", "description": "10-digit Indian mobile number"},
            },
            "required": [
                "provider_id",
                "date",
                "time",
                "patient_name",
                "age",
                "location",
                "phone",
            ],
        },
    },
]

_MARATHI_CUES = re.compile(
    r"\b(aahe|ahe|aahet|mala|mazha|mazi|karu|karaycha|dukhte|dukhto|dupari|sakali|sandhyakali|udya|havi|hava|aani|pan|taap|gudgha|kamar|chhati|pet|doke)\b",
    re.IGNORECASE,
)
_HINDI_CUES = re.compile(
    r"\b(hai|hain|mujhe|mera|meri|aapko|chahiye|karun|karo|dophar|dopahar|subah|shaam|kal|bukhar|khansi|sardi|dard|bacche|kya|ho|raha|rahi|aur)\b",
    re.IGNORECASE,
)
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_MARATHI_DEVANAGARI_CUES = re.compile(r"(आहे|आहेत|मला|माझं|उद्या|सकाळी|दुपारी|दुखते|दुखतो|करू|का|गुडघा|ताप)")


def detect_language(text: str, previous: str = "en") -> str:
    """Lightweight deterministic 5-way language/code-mix detector (mr, hi, en, hinglish, minglish)."""
    if not text or not text.strip():
        return previous
    has_devanagari = bool(_DEVANAGARI_RE.search(text))
    has_latin = bool(re.search(r"[A-Za-z]", text))
    if has_devanagari:
        if _MARATHI_DEVANAGARI_CUES.search(text):
            return "mr"
        return "hi"
    if has_latin:
        mr_hits = len(_MARATHI_CUES.findall(text))
        hi_hits = len(_HINDI_CUES.findall(text))
        if mr_hits > 0 and mr_hits >= hi_hits:
            return "minglish"
        if hi_hits > 0:
            return "hinglish"
        return "en"
    return previous


def _get_or_create_session(session_id: str) -> dict[str, Any]:
    with _SESSIONS_LOCK:
        if session_id not in SESSIONS:
            SESSIONS[session_id] = {
                "session_id": session_id,
                "pending_offer": None,
                "intake": {
                    "patient_name": None,
                    "age": None,
                    "location": None,
                    "phone": None,
                },
                "last_language": "en",
                "last_booking": None,
                "last_interaction_id": None,
                "history": [],
            }
        return SESSIONS[session_id]


def get_genai_client() -> genai.Client:
    """Create a Google GenAI client using GEMINI_API_KEY from environment."""
    if not GEMINI_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="GEMINI_API_KEY is not configured in the environment.",
        )
    return genai.Client(api_key=GEMINI_API_KEY)


def _execute_chat_tool(
    name: str,
    arguments: dict[str, Any],
    session: dict[str, Any],
) -> dict[str, Any]:
    """Dispatch a Gemini function_call to the deterministic scheduler and update session state."""
    args = arguments or {}

    if name == "summarize_day_buckets":
        res = summarize_day_buckets(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
        )
        if res.get("ok") and res.get("any_open"):
            first_open = res["all_open_slots"][0]
            session["pending_offer"] = {
                "provider_id": res["provider_id"],
                "provider_name": res["provider_name"],
                "date": res["date"],
                "time": first_open["time"],
                "bucket": first_open["bucket"],
            }
        return res

    if name == "negotiate_slot":
        res = negotiate_slot(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
            preferred_window=args.get("preferred_window"),
        )
        if res.get("ok") and res.get("available") and res.get("offered_slot"):
            session["pending_offer"] = {
                "provider_id": res["provider_id"],
                "provider_name": res["provider_name"],
                "date": res["offered_date"],
                "time": res["offered_time"],
                "bucket": res["offered_bucket"],
                "spillover_next_day": res["spillover_next_day"],
            }
        return res

    if name == "recommend_by_symptoms":
        symptoms_text = str(args.get("symptoms_text", ""))
        if symptoms_text:
            session["last_symptoms"] = symptoms_text
        res = recommend_by_symptoms(
            symptoms_text=symptoms_text,
            preferred_date=args.get("preferred_date") or scheduler.demo_today,
        )
        top = res.get("top_recommendation") if res.get("ok") else None
        if top and top.get("next_available_slot"):
            slot = top["next_available_slot"]
            session["pending_offer"] = {
                "provider_id": top["provider_id"],
                "provider_name": top["provider_name"],
                "date": slot["date"],
                "time": slot["time"],
                "bucket": slot["bucket"],
                "spillover_next_day": top.get("spillover_next_day", False),
            }
        return res

    if name == "validate_phone_number":
        res = validate_phone_number(args.get("phone"))
        if res.get("valid") and res.get("normalized_phone"):
            session["intake"]["phone"] = res["normalized_phone"]
        return res

    if name == "book_slot":
        for field in ("patient_name", "age", "location", "phone"):
            if args.get(field) is not None and args.get(field) != "":
                session["intake"][field] = args.get(field)

        res = book_slot(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
            time=str(args.get("time", "")),
            patient_name=args.get("patient_name"),
            age=args.get("age"),
            location=args.get("location"),
            phone=args.get("phone"),
        )
        if res.get("ok"):
            qr_url = f"/qr/{res['booking_id']}"
            res["qr_url"] = qr_url
            res["notification"] = send_booking_confirmation(res, qr_url)
            res["calendar"] = create_calendar_event(res)
            if session.get("last_symptoms"):
                res["symptoms"] = session["last_symptoms"]
                scheduler.set_booking_symptoms(res["booking_id"], session["last_symptoms"])
            if session.get("uid"):
                res["uid"] = session["uid"]
                scheduler.set_booking_uid(res["booking_id"], session["uid"])
                save_user_appointment(
                    session["uid"],
                    res,
                    symptoms=session.get("last_symptoms", ""),
                )
            session["intake"] = {
                "patient_name": res["patient_name"],
                "age": res["age"],
                "location": res["location"],
                "phone": res["phone"],
            }
            session["last_booking"] = copy.deepcopy(res)
            session["pending_offer"] = None
        return res

    return {"ok": False, "error": "unknown_tool", "message": f"Unknown tool: {name}"}


def _extract_interaction_text(interaction: Any) -> str:
    """Extract final text reply from a Gemini Interaction response."""
    output_text = getattr(interaction, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()

    texts: list[str] = []
    for step in getattr(interaction, "steps", None) or []:
        if getattr(step, "type", None) == "model_output":
            for part in getattr(step, "content", None) or []:
                if getattr(part, "type", None) == "text" and getattr(part, "text", None):
                    texts.append(part.text)
    return "\n".join(texts).strip()


def _extract_function_calls(interaction: Any) -> list[Any]:
    return [
        step
        for step in (getattr(interaction, "steps", None) or [])
        if getattr(step, "type", None) == "function_call"
    ]


def _build_session_context_note(session: dict[str, Any]) -> str:
    parts: list[str] = [f"- Detected caller language/style: {session['last_language']}"]
    if session.get("pending_offer"):
        parts.append(f"- Pending slot offer: {json.dumps(session['pending_offer'])}")
    filled_intake = {k: v for k, v in session["intake"].items() if v is not None}
    if filled_intake:
        parts.append(f"- Collected intake so far: {json.dumps(filled_intake)}")
    return "\n".join(parts)


def run_chat_turn(
    session: dict[str, Any],
    user_message: str,
) -> tuple[str, list[dict[str, Any]]]:
    """Run a single Gemini Interactions API turn with deterministic tool execution."""
    client = get_genai_client()
    base_instruction = build_chat_system_instruction(
        hospital_name=scheduler.hospital_name,
        demo_today=get_today_ist(),
        memory_context=build_memory_context(session.get("uid")),
    )
    system_instruction = (
        f"{base_instruction}\n\n# SESSION STATE\n{_build_session_context_note(session)}"
    )

    executed_tools: list[dict[str, Any]] = []
    next_input: Any = user_message
    prev_id: str | None = session.get("last_interaction_id")

    for _ in range(6):
        kwargs: dict[str, Any] = {
            "model": GEMINI_CHAT_MODEL,
            "input": next_input,
            "system_instruction": system_instruction,
            "tools": CHAT_TOOLS,
        }
        if prev_id:
            kwargs["previous_interaction_id"] = prev_id

        interaction = client.interactions.create(**kwargs)
        interaction_id = getattr(interaction, "id", None)
        if interaction_id:
            prev_id = interaction_id
            session["last_interaction_id"] = interaction_id

        function_calls = _extract_function_calls(interaction)
        if not function_calls:
            reply_text = _extract_interaction_text(interaction)
            return reply_text, executed_tools

        result_steps: list[dict[str, Any]] = []
        for fc in function_calls:
            fc_name = getattr(fc, "name", "")
            fc_args = getattr(fc, "arguments", None) or {}
            fc_id = getattr(fc, "id", "")
            tool_result = _execute_chat_tool(fc_name, fc_args, session)
            executed_tools.append(
                {"name": fc_name, "arguments": fc_args, "result": tool_result}
            )
            result_steps.append(
                {
                    "type": "function_result",
                    "call_id": fc_id,
                    "name": fc_name,
                    "result": json.dumps(tool_result, ensure_ascii=False),
                }
            )
        next_input = result_steps

    return (
        "I have your details ready—could you please confirm if you'd like me to proceed?",
        executed_tools,
    )


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


HOSPITAL_SESSION_COOKIE = "hospital_session"


def _sign_hospital_session(username: str, max_age: int | None = None) -> str:
    ttl = max_age if max_age is not None else app_config.HOSPITAL_SESSION_MAX_AGE
    payload = {"u": username, "exp": int(time.time()) + ttl}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(
        app_config.HOSPITAL_SESSION_SECRET.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload_b64}.{sig}"


def _verify_hospital_session(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    payload_b64, sig = token.split(".", 1)
    expected_sig = hmac.new(
        app_config.HOSPITAL_SESSION_SECRET.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        if not payload.get("u"):
            return None
        return payload
    except Exception:
        return None


@app.get("/", include_in_schema=False)
def landing_page() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "landing.html")


@app.get("/book", include_in_schema=False)
def patient_portal() -> FileResponse:
    return FileResponse(BASE_DIR / "static" / "index.html")


@app.get("/hospital/login", include_in_schema=False)
def hospital_login_page(request: Request) -> Response:
    if _verify_hospital_session(request.cookies.get(HOSPITAL_SESSION_COOKIE)):
        return RedirectResponse(url="/hospital", status_code=302)
    return FileResponse(BASE_DIR / "static" / "hospital_login.html")


@app.post("/hospital/login", include_in_schema=False)
async def hospital_login_submit(request: Request) -> Response:
    username = ""
    password = ""
    content_type = (request.headers.get("content-type") or "").lower()
    is_json = "application/json" in content_type

    if is_json:
        try:
            body = await request.json()
            if isinstance(body, dict):
                username = str(body.get("username") or "").strip()
                password = str(body.get("password") or "")
        except Exception:
            pass
    else:
        form = await request.form()
        username = str(form.get("username") or "").strip()
        password = str(form.get("password") or "")

    valid_user = secrets.compare_digest(username, app_config.HOSPITAL_ADMIN_USER)
    valid_pass = secrets.compare_digest(password, app_config.HOSPITAL_ADMIN_PASS)
    if not (valid_user and valid_pass):
        return JSONResponse(
            status_code=401,
            content={"ok": False, "detail": "Invalid username or password."},
        )

    token = _sign_hospital_session(username)
    if is_json or "application/json" in (request.headers.get("accept") or "").lower():
        resp: Response = JSONResponse(
            status_code=200,
            content={"ok": True, "redirect": "/hospital"},
        )
    else:
        resp = RedirectResponse(url="/hospital", status_code=302)

    resp.set_cookie(
        key=HOSPITAL_SESSION_COOKIE,
        value=token,
        max_age=app_config.HOSPITAL_SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        path="/",
    )
    return resp


@app.post("/hospital/logout", include_in_schema=False)
def hospital_logout() -> RedirectResponse:
    resp = RedirectResponse(url="/hospital/login", status_code=302)
    resp.delete_cookie(key=HOSPITAL_SESSION_COOKIE, path="/")
    return resp


@app.get("/hospital", include_in_schema=False)
def hospital_board(request: Request) -> Response:
    if not _verify_hospital_session(request.cookies.get(HOSPITAL_SESSION_COOKIE)):
        return RedirectResponse(url="/hospital/login", status_code=302)
    return FileResponse(BASE_DIR / "static" / "hospital.html")


@app.get("/health")
def health() -> dict[str, Any]:
    available_dates = get_rolling_week_dates()
    today_ist = available_dates[0]
    return {
        "status": "ok",
        "hospital": scheduler.hospital_name,
        "today": today_ist,
        "demo_today": today_ist,
        "available_dates": available_dates,
    }


@app.get("/providers")
def get_providers() -> dict[str, Any]:
    raw = list_providers()
    available_dates = raw.get("available_dates") or get_rolling_week_dates()
    today_ist = available_dates[0]

    def _enrich(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        enriched: list[dict[str, Any]] = []
        for item in items:
            entry = copy.deepcopy(item)
            today_summary = summarize_day_buckets(item["id"], today_ist)
            entry["today_buckets"] = {
                "date": today_ist,
                "weekday": today_summary.get("weekday", ""),
                "buckets": today_summary["buckets"],
                "open_slots": today_summary["open_slots"],
                "full_buckets": today_summary["full_buckets"],
                "open_buckets": today_summary["open_buckets"],
                "any_open": today_summary["any_open"],
            }
            all_dates = sorted(set(item.get("slots", {}).keys()) | set(available_dates))
            entry["buckets_by_date"] = {
                d: summarize_day_buckets(item["id"], d)["buckets"]
                for d in all_dates
            }
            enriched.append(entry)
        return enriched

    return {
        "hospital": raw["hospital"],
        "today": today_ist,
        "demo_today": today_ist,
        "available_dates": available_dates,
        "available_date_info": [get_date_info(d) for d in available_dates],
        "doctors": _enrich(raw["doctors"]),
        "radiology": _enrich(raw["radiology"]),
        "bookings_count": len(list_bookings()),
    }


@app.get("/providers/{provider_id}/day")
def get_provider_day(provider_id: str, date: str | None = None) -> dict[str, Any]:
    target_date = date.strip() if isinstance(date, str) and date.strip() else get_today_ist()
    schedule = get_provider_day_schedule(provider_id, target_date)
    if not schedule.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=schedule.get("message", f"Provider '{provider_id}' not found."),
        )
    return schedule


@app.post("/chat")
def chat(
    req: ChatRequest,
    authorization: str | None = Header(default=None),
    x_demo_user: str | None = Header(default=None),
) -> dict[str, Any]:
    session = _get_or_create_session(req.session_id)
    user = resolve_optional_user(
        token=authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None,
        x_demo_user=x_demo_user,
    )
    if user:
        session["uid"] = user["uid"]
    session["last_language"] = detect_language(req.message, session["last_language"])

    # 1. Pre-LLM prompt-injection & PII exfiltration guardrail
    guard = check_prompt_injection(req.message)
    if guard["blocked"]:
        safe_reply = guard["safe_reply"]
        session["history"].append({"role": "user", "text": req.message})
        session["history"].append({"role": "assistant", "text": safe_reply})
        return {
            "session_id": req.session_id,
            "reply": safe_reply,
            "blocked": True,
            "guardrail_reason": guard["reason"],
            "language": session["last_language"],
            "tool_calls": [],
            "pending_offer": copy.deepcopy(session["pending_offer"]),
            "intake": copy.deepcopy(session["intake"]),
            "booking": copy.deepcopy(session["last_booking"]),
        }

    # 2. Gemini Interactions API turn with tool calling
    raw_reply, tool_calls = run_chat_turn(session, req.message)

    # 3. Post-LLM PII & secret redaction guardrail
    allowed_phone = (
        session["last_booking"]["phone"]
        if session.get("last_booking")
        else session["intake"].get("phone")
    )
    allowed_booking_id = (
        session["last_booking"]["booking_id"]
        if session.get("last_booking")
        else None
    )
    clean_reply = sanitize_output(
        raw_reply,
        allowed_booking_phone=allowed_phone,
        allowed_booking_id=allowed_booking_id,
    )

    session["history"].append({"role": "user", "text": req.message})
    session["history"].append({"role": "assistant", "text": clean_reply})

    return {
        "session_id": req.session_id,
        "reply": clean_reply,
        "blocked": False,
        "guardrail_reason": None,
        "language": session["last_language"],
        "tool_calls": tool_calls,
        "pending_offer": copy.deepcopy(session["pending_offer"]),
        "intake": copy.deepcopy(session["intake"]),
        "booking": copy.deepcopy(session["last_booking"]),
    }


@app.post("/reset")
def reset() -> dict[str, Any]:
    reset_scheduler()
    with _SESSIONS_LOCK:
        cleared = len(SESSIONS)
        SESSIONS.clear()
    return {
        "status": "reset",
        "hospital": scheduler.hospital_name,
        "demo_today": scheduler.demo_today,
        "sessions_cleared": cleared,
    }


@app.get("/bookings")
def get_bookings() -> dict[str, Any]:
    bookings = list_bookings()
    checked_in_count = sum(1 for b in bookings if b.get("status") == "CHECKED_IN")
    return {
        "hospital": scheduler.hospital_name,
        "demo_today": scheduler.demo_today,
        "total": len(bookings),
        "checked_in": checked_in_count,
        "bookings": bookings,
    }


@app.get("/qr/{booking_id}")
def get_qr_pass(booking_id: str) -> Response:
    booking = get_booking(booking_id)
    if booking is None:
        raise HTTPException(
            status_code=404,
            detail=f"Booking '{booking_id}' not found.",
        )

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(json.dumps(booking["qr_payload"], separators=(",", ":")))
    qr.make(fit=True)
    img = qr.make_image(
        image_factory=PilImage,
        fill_color="black",
        back_color="white",
    )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(content=buf.getvalue(), media_type="image/png")


@app.post("/checkin/{booking_id}")
def checkin(booking_id: str) -> dict[str, Any]:
    res = checkin_booking(booking_id)
    if not res.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=res.get("message", f"Booking '{booking_id}' not found."),
        )
    if res.get("status") == "CHECKED_IN":
        uid = (res.get("booking") or {}).get("uid")
        update_appointment_status(booking_id, "CHECKED_IN", uid=uid)
    return res


class MedicineItem(BaseModel):
    name: str = Field(..., min_length=1)
    dosage: str = Field(..., min_length=1)
    duration: str = Field(..., min_length=1)


class PrescriptionRequest(BaseModel):
    diagnosis: str = Field(..., min_length=1)
    medicines: list[MedicineItem] = Field(default_factory=list)
    advice: str = ""
    follow_up_date: str | None = None
    symptoms: str | None = None


@app.get("/auth/config")
def auth_config() -> dict[str, Any]:
    return {
        "enabled": app_config.ENABLE_FIREBASE,
        "project_id": app_config.FIREBASE_PROJECT_ID,
        "web_api_key": app_config.FIREBASE_WEB_API_KEY,
    }


@app.get("/my/appointments")
def my_appointments(
    authorization: str | None = Header(default=None),
    x_demo_user: str | None = Header(default=None),
) -> dict[str, Any]:
    user = get_current_user(authorization=authorization, x_demo_user=x_demo_user)
    appointments = get_patient_history(user["uid"])
    return {
        "user": user,
        "total": len(appointments),
        "appointments": appointments,
    }


@app.post("/bookings/{booking_id}/prescription")
def add_prescription(booking_id: str, req: PrescriptionRequest) -> dict[str, Any]:
    prescription = req.model_dump(exclude={"symptoms"})
    completed = complete_booking(
        booking_id=booking_id,
        prescription=prescription,
        symptoms=req.symptoms,
    )
    if not completed.get("ok"):
        raise HTTPException(
            status_code=404,
            detail=completed.get("message", f"Booking '{booking_id}' not found."),
        )
    booking = completed["booking"]
    memory_record = complete_visit_with_prescription(
        booking=booking,
        prescription=prescription,
        uid=booking.get("uid"),
        symptoms=req.symptoms,
    )
    return {
        "ok": True,
        "status": "COMPLETED",
        "booking_id": booking["booking_id"],
        "booking": booking,
        "memory_record": memory_record,
    }


@app.get("/booking/{booking_id}/ics")
def download_booking_ics(booking_id: str) -> Response:
    booking = get_booking(booking_id)
    if booking is None:
        raise HTTPException(
            status_code=404,
            detail=f"Booking '{booking_id}' not found.",
        )
    ics_body = build_ics_content(booking)
    bid = booking["booking_id"]
    return Response(
        content=ics_body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{bid}.ics"'},
    )


@app.websocket("/ws/voice")
async def websocket_voice(
    websocket: WebSocket,
    token: str | None = None,
    demo_user: str | None = None,
) -> None:
    """Live bidirectional browser voice bridge (16 kHz PCM in / 24 kHz PCM out + transcripts + tools)."""
    await websocket.accept()
    user = resolve_optional_user(token=token, x_demo_user=demo_user)
    uid = user["uid"] if user else None
    memory_context = build_memory_context(uid) if uid else ""
    channel = BrowserWebSocketChannel(websocket)
    try:
        await run_voice_bridge(channel, uid=uid, memory_context=memory_context)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        try:
            await channel.send_event(
                {
                    "type": "error",
                    "message": sanitize_output(str(exc)),
                }
            )
            await websocket.close(code=1011)
        except Exception:
            pass


@app.websocket("/ws/telephony")
async def websocket_telephony(websocket: WebSocket) -> None:
    """Gated telephony WebSocket endpoint (Twilio/Exotel 8 kHz mu-law <-> Gemini Live)."""
    await websocket.accept()
    if not app_config.ENABLE_TELEPHONY:
        await websocket.send_json(
            {
                "type": "telephony_disabled",
                "enabled": False,
                "message": (
                    "Virtual-number telephony bridge is gated off (ENABLE_TELEPHONY=false). "
                    "Set ENABLE_TELEPHONY=true in .env to stream 8 kHz mu-law calls."
                ),
            }
        )
        await websocket.close(code=1008)
        return

    channel = TelephonyChannel(websocket)
    try:
        await run_voice_bridge(channel)
    except WebSocketDisconnect:
        pass
    except Exception:
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
