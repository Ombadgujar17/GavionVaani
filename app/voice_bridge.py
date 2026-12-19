"""Decoupled Gemini 4 Live bidirectional voice bridge and telephony stub."""

from __future__ import annotations

import abc
import asyncio
import base64
import copy
import json
import re
import struct
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

import app.config as app_config
from app.calendar_sync import create_calendar_event
from app.guardrails import check_prompt_injection, sanitize_output
from app.notifier import send_booking_confirmation
from app.patient_memory import save_user_appointment
from app.prompts import build_live_system_instruction
from app.scheduler import (
    book_slot,
    get_today_ist,
    negotiate_slot,
    recommend_by_symptoms,
    scheduler,
    summarize_day_buckets,
    validate_phone_number,
)

# Live API FunctionDeclarations for BidiGenerateContent (v1beta)
LIVE_FUNCTION_DECLARATIONS: list[types.FunctionDeclaration] = [
    types.FunctionDeclaration(
        name="summarize_day_buckets",
        description=(
            "Return morning (<12:00), noon (12:00-14:30), and evening (>15:00) "
            "slot availability for a doctor or radiology modality on a given date."
        ),
        parameters_json_schema={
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
    ),
    types.FunctionDeclaration(
        name="negotiate_slot",
        description=(
            "Negotiate the best open slot on the requested day first across morning/noon/evening buckets; "
            "spill over to the next day only when all three buckets on the requested day are full."
        ),
        parameters_json_schema={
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
    ),
    types.FunctionDeclaration(
        name="recommend_by_symptoms",
        description=(
            "Match everyday Marathi, Hindi, English, Hinglish, or Minglish symptoms against "
            "doctors and radiology modalities and return ranked recommendations with live slot buckets."
        ),
        parameters_json_schema={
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
    ),
    types.FunctionDeclaration(
        name="validate_phone_number",
        description=(
            "Immediately validate an Indian 10-digit mobile number (stripping +91, spaces, dashes) "
            "as soon as the caller provides it. Reject 9-digit or 18-digit numbers right away."
        ),
        parameters_json_schema={
            "type": "object",
            "properties": {
                "phone": {
                    "type": "string",
                    "description": "Phone number spoken by the caller.",
                },
            },
            "required": ["phone"],
        },
    ),
    types.FunctionDeclaration(
        name="book_slot",
        description=(
            "Validate patient intake (full name, age 1-120, location, 10-digit Indian mobile number) "
            "and atomically book an open appointment slot."
        ),
        parameters_json_schema={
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
    ),
]


def _is_tiny_zero_chunk(audio_bytes: bytes) -> bool:
    """Filter empty or <=4-byte all-zero leading 24 kHz PCM chunks per Live API best practices."""
    if not audio_bytes:
        return True
    if len(audio_bytes) <= 4 and all(b == 0 for b in audio_bytes):
        return True
    return False


class AudioChannel(abc.ABC):
    """Transport-agnostic audio channel decoupling Gemini Live from Browser WS or Telephony."""

    @abc.abstractmethod
    async def receive_pcm16k(self) -> bytes | None:
        """Receive next 16 kHz 16-bit little-endian mono PCM audio chunk, or None on EOF."""

    @abc.abstractmethod
    async def send_pcm24k(self, audio_bytes: bytes) -> None:
        """Send 24 kHz 16-bit little-endian mono PCM audio chunk to the caller."""

    @abc.abstractmethod
    async def send_event(self, payload: dict[str, Any]) -> None:
        """Send structured JSON control/transcript/booking events to the client."""


class BrowserWebSocketChannel(AudioChannel):
    """Browser WebSocket channel streaming 16 kHz PCM in, 24 kHz PCM out, and JSON transcript events."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self._text_queue: asyncio.Queue[str] = asyncio.Queue()
        self._audio_stream_end_requested: bool = False

    def pop_pending_text(self) -> str | None:
        try:
            return self._text_queue.get_nowait()
        except asyncio.QueueEmpty:
            return None

    def consume_audio_stream_end(self) -> bool:
        if self._audio_stream_end_requested:
            self._audio_stream_end_requested = False
            return True
        return False

    async def receive_pcm16k(self) -> bytes | None:
        while True:
            try:
                message = await self.websocket.receive()
            except (WebSocketDisconnect, RuntimeError):
                return None

            msg_type = message.get("type")
            if msg_type == "websocket.disconnect":
                return None

            raw_bytes = message.get("bytes")
            if raw_bytes is not None:
                return raw_bytes

            raw_text = message.get("text")
            if raw_text is not None:
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue

                kind = data.get("type")
                if kind == "audio" and data.get("data"):
                    return base64.b64decode(data["data"])
                if kind == "text" and isinstance(data.get("text"), str):
                    await self._text_queue.put(data["text"])
                    return b""
                if kind == "audio_stream_end":
                    self._audio_stream_end_requested = True
                    return b""
                if kind == "ping":
                    await self.send_event({"type": "pong"})
                    continue
                if kind in {"stop", "hangup"}:
                    return None

    async def send_pcm24k(self, audio_bytes: bytes) -> None:
        if _is_tiny_zero_chunk(audio_bytes):
            return
        await self.websocket.send_bytes(audio_bytes)

    async def send_event(self, payload: dict[str, Any]) -> None:
        await self.websocket.send_json(payload)


def _mulaw_byte_to_linear16(u_val: int) -> int:
    """Decode one G.711 mu-law byte into signed 16-bit PCM (Python 3.15+ safe, no audioop needed)."""
    u_val = (~u_val) & 0xFF
    sign = u_val & 0x80
    exponent = (u_val >> 4) & 0x07
    mantissa = u_val & 0x0F
    sample = ((mantissa << 3) + 0x84) << exponent
    sample -= 0x84
    return -sample if sign else sample


def _linear16_to_mulaw_byte(sample: int) -> int:
    """Encode one signed 16-bit PCM sample into a G.711 mu-law byte."""
    bias = 0x84
    clip = 32635
    sign = 0x80 if sample < 0 else 0x00
    if sample < 0:
        sample = -sample
    if sample > clip:
        sample = clip
    sample += bias

    exponent = 7
    exp_mask = 0x4000
    while exponent > 0 and (sample & exp_mask) == 0:
        exponent -= 1
        exp_mask >>= 1

    mantissa = (sample >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa)) & 0xFF


class TelephonyChannel(AudioChannel):
    """Gated telephony WebSocket adapter (Twilio/Exotel 8 kHz mu-law <-> 16 kHz / 24 kHz PCM).

    Activated when ENABLE_TELEPHONY=true in .env without any changes to scheduler, guardrails,
    or the core Gemini Live bridge.
    """

    def __init__(self, websocket: WebSocket, stream_sid: str | None = None) -> None:
        self.websocket = websocket
        self.stream_sid = stream_sid

    @staticmethod
    def mulaw_8k_to_pcm_16k(mulaw_bytes: bytes) -> bytes:
        """Convert incoming 8 kHz G.711 mu-law telephony audio to 16 kHz 16-bit LE mono PCM."""
        if not mulaw_bytes:
            return b""
        samples_8k = [_mulaw_byte_to_linear16(b) for b in mulaw_bytes]
        out_16k: list[int] = []
        for idx, curr in enumerate(samples_8k):
            out_16k.append(curr)
            nxt = samples_8k[idx + 1] if idx + 1 < len(samples_8k) else curr
            out_16k.append((curr + nxt) // 2)
        return struct.pack(f"<{len(out_16k)}h", *out_16k)

    @staticmethod
    def pcm_24k_to_mulaw_8k(pcm24k_bytes: bytes) -> bytes:
        """Downsample 24 kHz 16-bit LE mono PCM (3:1) and encode to 8 kHz G.711 mu-law."""
        if len(pcm24k_bytes) < 2:
            return b""
        usable = len(pcm24k_bytes) - (len(pcm24k_bytes) % 2)
        samples_24k = struct.unpack(f"<{usable // 2}h", pcm24k_bytes[:usable])
        encoded = bytearray(_linear16_to_mulaw_byte(samples_24k[i]) for i in range(0, len(samples_24k), 3))
        return bytes(encoded)

    async def receive_pcm16k(self) -> bytes | None:
        while True:
            try:
                raw_text = await self.websocket.receive_text()
            except (WebSocketDisconnect, RuntimeError):
                return None

            try:
                event = json.loads(raw_text)
            except json.JSONDecodeError:
                continue

            ev_type = event.get("event")
            if ev_type == "start":
                self.stream_sid = event.get("start", {}).get("streamSid") or self.stream_sid
                continue
            if ev_type == "media":
                payload_b64 = event.get("media", {}).get("payload", "")
                if payload_b64:
                    mulaw_bytes = base64.b64decode(payload_b64)
                    return self.mulaw_8k_to_pcm_16k(mulaw_bytes)
            if ev_type == "stop":
                return None

    async def send_pcm24k(self, audio_bytes: bytes) -> None:
        if _is_tiny_zero_chunk(audio_bytes):
            return
        mulaw_bytes = self.pcm_24k_to_mulaw_8k(audio_bytes)
        if not mulaw_bytes:
            return
        payload = {
            "event": "media",
            "streamSid": self.stream_sid or "telephony-stub",
            "media": {"payload": base64.b64encode(mulaw_bytes).decode("ascii")},
        }
        await self.websocket.send_json(payload)

    async def send_event(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "interrupted" and self.stream_sid:
            await self.websocket.send_json({"event": "clear", "streamSid": self.stream_sid})


def build_live_connect_config(
    hospital_name: str | None = None,
    demo_today: str | None = None,
    voice_name: str = "Aoede",
    memory_context: str | None = None,
) -> types.LiveConnectConfig:
    """Build v1beta LiveConnectConfig for gemini-4-live with AUDIO output, transcriptions, and tools."""
    instruction_text = build_live_system_instruction(
        hospital_name=hospital_name or scheduler.hospital_name,
        demo_today=demo_today or get_today_ist(),
        memory_context=memory_context,
    )
    return types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
            )
        ),
        system_instruction=types.Content(
            parts=[types.Part(text=instruction_text)]
        ),
        tools=[types.Tool(function_declarations=LIVE_FUNCTION_DECLARATIONS)],
    )


_EXPLICIT_EN_RE = re.compile(
    r"\b(speak\s+(in\s+)?english|english\s+(only|please)|in\s+english|"
    r"(i\s+)?(don'?t|do\s+not)\s+understand\s+(hindi|marathi)|no\s+hindi|no\s+marathi)\b",
    re.IGNORECASE,
)
_EXPLICIT_MR_RE = re.compile(
    r"\b(speak\s+(in\s+)?marathi|marathi\s+(madhe|mein)\s+(bola|bolo)|in\s+marathi)\b",
    re.IGNORECASE,
)
_EXPLICIT_HI_RE = re.compile(
    r"\b(speak\s+(in\s+)?hindi|hindi\s+(mein|me)\s+(bolo|baat)|in\s+hindi)\b",
    re.IGNORECASE,
)
_MARATHI_ROMAN_CUES = re.compile(
    r"\b(aahe|ahe|aahet|mala|mazha|mazi|karu|karaycha|dukhte|dukhto|dupari|sakali|sandhyakali|udya|havi|hava|aani|pan|taap|gudgha|kamar|chhati|pet|doke)\b",
    re.IGNORECASE,
)
_HINDI_ROMAN_CUES = re.compile(
    r"\b(hai|hain|mujhe|mera|meri|aapko|chahiye|karun|karo|dophar|dopahar|subah|shaam|kal|bukhar|khansi|sardi|dard|bacche|kya|ho|raha|rahi|aur)\b",
    re.IGNORECASE,
)
_DEVANAGARI_CHARS_RE = re.compile(r"[\u0900-\u097F]")
_MARATHI_DEV_CUES = re.compile(r"(आहे|आहेत|मला|माझं|उद्या|सकाळी|दुपारी|दुखते|दुखतो|करू|का|गुडघा|ताप)")


def detect_caller_language(text: str, previous: str = "en") -> str:
    """Detect caller language/code-mix and strictly honor explicit language overrides."""
    if not text or not text.strip():
        return previous
    if _EXPLICIT_EN_RE.search(text):
        return "en"
    if _EXPLICIT_MR_RE.search(text):
        return "mr"
    if _EXPLICIT_HI_RE.search(text):
        return "hi"
    if _DEVANAGARI_CHARS_RE.search(text):
        return "mr" if _MARATHI_DEV_CUES.search(text) else "hi"
    if re.search(r"[A-Za-z]", text):
        mr_hits = len(_MARATHI_ROMAN_CUES.findall(text))
        hi_hits = len(_HINDI_ROMAN_CUES.findall(text))
        if mr_hits > 0 and mr_hits >= hi_hits:
            return "minglish"
        if hi_hits > 0:
            return "hinglish"
        return "en"
    return previous


def get_live_genai_client() -> genai.Client:
    """Create a v1beta Google GenAI client for Gemini Live."""
    if not app_config.GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not configured in .env")
    return genai.Client(
        api_key=app_config.GEMINI_API_KEY,
        http_options={"api_version": "v1beta"},
    )


def execute_guarded_live_tool(
    name: str,
    arguments: dict[str, Any] | None,
    call_state: dict[str, Any],
) -> dict[str, Any]:
    """Execute a scheduler tool for a Live voice call with pre-input and post-output guardrails."""
    args = arguments or {}

    # 1. Pre-execution guardrail check across all string arguments
    for val in args.values():
        if isinstance(val, str):
            guard = check_prompt_injection(val)
            if guard["blocked"]:
                return {
                    "ok": False,
                    "blocked": True,
                    "error": "guardrail_blocked",
                    "reason": guard["reason"],
                    "message": guard["safe_reply"],
                }

    # 2. Dispatch to deterministic scheduler
    if name == "summarize_day_buckets":
        raw_res = summarize_day_buckets(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
        )
    elif name == "negotiate_slot":
        raw_res = negotiate_slot(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
            preferred_window=args.get("preferred_window"),
        )
    elif name == "recommend_by_symptoms":
        symptoms_text = str(args.get("symptoms_text", ""))
        if symptoms_text:
            call_state["last_symptoms"] = symptoms_text
            call_state["current_language"] = detect_caller_language(
                symptoms_text, call_state.get("current_language", "en")
            )
        raw_res = recommend_by_symptoms(
            symptoms_text=symptoms_text,
            preferred_date=args.get("preferred_date") or scheduler.demo_today,
        )
    elif name == "validate_phone_number":
        raw_res = validate_phone_number(args.get("phone"))
        if raw_res.get("valid") and raw_res.get("normalized_phone"):
            call_state["caller_phone"] = raw_res["normalized_phone"]
    elif name == "book_slot":
        if args.get("phone"):
            call_state["caller_phone"] = str(args["phone"])
        raw_res = book_slot(
            provider_id=str(args.get("provider_id", "")),
            date=str(args.get("date", scheduler.demo_today)),
            time=str(args.get("time", "")),
            patient_name=args.get("patient_name"),
            age=args.get("age"),
            location=args.get("location"),
            phone=args.get("phone"),
        )
        if raw_res.get("ok"):
            qr_url = f"/qr/{raw_res['booking_id']}"
            raw_res["qr_url"] = qr_url
            raw_res["notification"] = send_booking_confirmation(raw_res, qr_url)
            raw_res["calendar"] = create_calendar_event(raw_res)
            if call_state.get("last_symptoms"):
                raw_res["symptoms"] = call_state["last_symptoms"]
                scheduler.set_booking_symptoms(raw_res["booking_id"], call_state["last_symptoms"])
            if call_state.get("uid"):
                raw_res["uid"] = call_state["uid"]
                scheduler.set_booking_uid(raw_res["booking_id"], call_state["uid"])
                save_user_appointment(
                    call_state["uid"],
                    raw_res,
                    symptoms=call_state.get("last_symptoms", ""),
                )
            call_state["caller_phone"] = raw_res["phone"]
            call_state["booking_id"] = raw_res["booking_id"]
            call_state["last_booking"] = copy.deepcopy(raw_res)
    else:
        raw_res = {
            "ok": False,
            "error": "unknown_tool",
            "message": f"Unknown tool: {name}",
        }

    # 3. Attach current caller language lock and run post-execution PII/secret sanitization
    if isinstance(raw_res, dict):
        raw_res["reply_language"] = call_state.get("current_language", "en")
    serialized = json.dumps(raw_res, ensure_ascii=False)
    sanitized_json = sanitize_output(
        serialized,
        allowed_booking_phone=call_state.get("caller_phone"),
        allowed_booking_id=call_state.get("booking_id"),
    )
    return json.loads(sanitized_json)


async def run_voice_bridge(
    channel: AudioChannel,
    model: str | None = None,
    uid: str | None = None,
    memory_context: str | None = None,
) -> None:
    """Bridge an AudioChannel bidirectionally with Gemini 4 Live (v1beta BidiGenerateContent)."""
    client = get_live_genai_client()
    live_model = model or app_config.GEMINI_LIVE_MODEL
    config = build_live_connect_config(memory_context=memory_context)
    call_state: dict[str, Any] = {
        "uid": uid,
        "last_symptoms": "",
        "current_language": "en",
        "caller_phone": None,
        "booking_id": None,
        "last_booking": None,
    }

    async with client.aio.live.connect(model=live_model, config=config) as live_session:
        await channel.send_event(
            {
                "type": "session_ready",
                "model": live_model,
                "hospital": scheduler.hospital_name,
                "demo_today": scheduler.demo_today,
            }
        )

        stop_event = asyncio.Event()

        async def _upstream_audio_loop() -> None:
            try:
                while not stop_event.is_set():
                    pcm_bytes = await channel.receive_pcm16k()
                    if pcm_bytes is None:
                        stop_event.set()
                        break

                    if isinstance(channel, BrowserWebSocketChannel):
                        pending_text = channel.pop_pending_text()
                        if pending_text:
                            call_state["current_language"] = detect_caller_language(
                                pending_text, call_state.get("current_language", "en")
                            )
                            guard = check_prompt_injection(pending_text)
                            if guard["blocked"]:
                                await channel.send_event(
                                    {
                                        "type": "transcript",
                                        "role": "assistant",
                                        "text": guard["safe_reply"],
                                        "blocked": True,
                                    }
                                )
                                continue
                            await live_session.send_realtime_input(text=pending_text)

                        if channel.consume_audio_stream_end():
                            await live_session.send_realtime_input(audio_stream_end=True)

                    if pcm_bytes:
                        await live_session.send_realtime_input(
                            audio=types.Blob(
                                data=pcm_bytes,
                                mime_type="audio/pcm;rate=16000",
                            )
                        )
            finally:
                stop_event.set()

        async def _downstream_gemini_loop() -> None:
            try:
                while not stop_event.is_set():
                    got_any = False
                    async for response in live_session.receive():
                        got_any = True
                        if response.server_content:
                            sc = response.server_content

                            if sc.model_turn and sc.model_turn.parts:
                                for part in sc.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        await channel.send_pcm24k(part.inline_data.data)

                            if sc.input_transcription and sc.input_transcription.text:
                                user_text = sc.input_transcription.text
                                call_state["current_language"] = detect_caller_language(
                                    user_text, call_state.get("current_language", "en")
                                )
                                guard = check_prompt_injection(user_text)
                                await channel.send_event(
                                    {
                                        "type": "transcript",
                                        "role": "user",
                                        "text": user_text,
                                        "blocked": guard["blocked"],
                                    }
                                )

                            if sc.output_transcription and sc.output_transcription.text:
                                safe_text = sanitize_output(
                                    sc.output_transcription.text,
                                    allowed_booking_phone=call_state.get("caller_phone"),
                                    allowed_booking_id=call_state.get("booking_id"),
                                )
                                await channel.send_event(
                                    {
                                        "type": "transcript",
                                        "role": "assistant",
                                        "text": safe_text,
                                    }
                                )

                            if sc.interrupted:
                                await channel.send_event({"type": "interrupted"})

                            if sc.turn_complete:
                                await channel.send_event({"type": "turn_complete"})

                        if response.tool_call and response.tool_call.function_calls:
                            fn_responses: list[types.FunctionResponse] = []
                            for fc in response.tool_call.function_calls:
                                fc_name = fc.name or ""
                                fc_args = dict(fc.args) if fc.args else {}
                                result_dict = execute_guarded_live_tool(
                                    fc_name, fc_args, call_state
                                )
                                fn_responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc_name,
                                        response=result_dict,
                                    )
                                )
                                await channel.send_event(
                                    {
                                        "type": "tool_call",
                                        "name": fc_name,
                                        "arguments": fc_args,
                                        "result": result_dict,
                                    }
                                )
                                if fc_name == "book_slot" and result_dict.get("ok") and result_dict.get("status") == "CONFIRMED":
                                    await channel.send_event(
                                        {
                                            "type": "booking_confirmed",
                                            "booking": result_dict,
                                        }
                                    )

                            if fn_responses:
                                await live_session.send_tool_response(
                                    function_responses=fn_responses
                                )

                    if not got_any:
                        break
            finally:
                stop_event.set()

        upstream_task = asyncio.create_task(_upstream_audio_loop())
        downstream_task = asyncio.create_task(_downstream_gemini_loop())
        done, pending = await asyncio.wait(
            {upstream_task, downstream_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                raise exc
