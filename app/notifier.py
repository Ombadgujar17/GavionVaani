"""Plug-and-play WhatsApp/SMS messaging adapter gated by ENABLE_WHATSAPP."""

from __future__ import annotations

from typing import Any

import app.config as app_config


def format_booking_message(booking: dict[str, Any], qr_url: str) -> str:
    """Format a clear WhatsApp/SMS appointment confirmation preview."""
    hospital = booking.get("hospital") or app_config.HOSPITAL_NAME
    patient_name = booking.get("patient_name", "Patient")
    provider_name = booking.get("provider_name", "Doctor")
    department = booking.get("department", "")
    date = booking.get("date", "")
    time = booking.get("time", "")
    booking_id = booking.get("booking_id", "")
    room = booking.get("room")
    prep_note = booking.get("prep_note")
    queue_heads_up = booking.get("queue_heads_up")

    lines = [
        f"*{hospital}* — Appointment Confirmed",
        f"Patient: {patient_name}",
        f"With: {provider_name}" + (f" ({department})" if department else ""),
        f"When: {date} at {time}",
        f"Booking ID: {booking_id}",
    ]
    if room:
        lines.append(f"Room: {room}")
    if queue_heads_up:
        lines.append(f"Queue: {queue_heads_up}")
    if prep_note:
        lines.append(f"Prep Note: {prep_note}")
    lines.append(f"QR Check-In Pass: {qr_url}")
    return "\n".join(lines)


def _send_via_provider(
    to_phone: str,
    message_text: str,
    booking: dict[str, Any],
    qr_url: str,
) -> dict[str, Any]:
    """Placeholder hook for WhatsApp Cloud API or Twilio SMS integration.

    Replace this body with an HTTP call to Meta WhatsApp Cloud API or Twilio
    when ENABLE_WHATSAPP=true in production; scheduler.py and voice_bridge.py
    require zero changes.
    """
    return {
        "sent": False,
        "mode": "provider_stub",
        "to": to_phone,
        "preview_text": message_text,
        "detail": "WhatsApp/SMS provider credentials not configured in _send_via_provider.",
    }


def send_booking_confirmation(
    booking: dict[str, Any],
    qr_url: str,
) -> dict[str, Any]:
    """Send or preview a booking confirmation message without blocking the booking."""
    to_phone = str(booking.get("phone") or "")
    preview_text = format_booking_message(booking, qr_url)

    if not app_config.ENABLE_WHATSAPP:
        return {
            "sent": False,
            "mode": "demo_preview",
            "to": to_phone,
            "preview_text": preview_text,
        }

    try:
        result = _send_via_provider(
            to_phone=to_phone,
            message_text=preview_text,
            booking=booking,
            qr_url=qr_url,
        )
        result.setdefault("to", to_phone)
        result.setdefault("preview_text", preview_text)
        return result
    except Exception as exc:
        return {
            "sent": False,
            "mode": "provider_error",
            "to": to_phone,
            "preview_text": preview_text,
            "error": str(exc),
        }
