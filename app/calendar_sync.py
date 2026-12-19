"""Optional Google Calendar sync gated by GOOGLE_CALENDAR_ENABLED with RFC 5545 .ics fallback."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import app.config as app_config

IST = ZoneInfo("Asia/Kolkata")


def _escape_ics_text(value: str) -> str:
    """Escape special characters per RFC 5545 TEXT value rules."""
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _parse_slot_datetimes(date_str: str, time_str: str, duration_minutes: int = 30) -> tuple[datetime, datetime]:
    start_naive = datetime.strptime(f"{date_str.strip()} {time_str.strip()}", "%Y-%m-%d %H:%M")
    start_ist = start_naive.replace(tzinfo=IST)
    end_ist = start_ist + timedelta(minutes=duration_minutes)
    return start_ist, end_ist


def build_ics_content(booking: dict[str, Any]) -> str:
    """Generate a valid RFC 5545 .ics calendar invite in Asia/Kolkata timezone."""
    booking_id = str(booking.get("booking_id", "GV-2026-0000"))
    hospital = str(booking.get("hospital") or app_config.HOSPITAL_NAME)
    provider_name = str(booking.get("provider_name", "Doctor"))
    department = str(booking.get("department", ""))
    room = str(booking.get("room") or "")
    date_str = str(booking.get("date", "2026-12-19"))
    time_str = str(booking.get("time", "12:00"))
    prep_note = booking.get("prep_note")
    qr_url = str(booking.get("qr_url") or f"/qr/{booking_id}")

    start_ist, end_ist = _parse_slot_datetimes(date_str, time_str)
    dtstamp_utc = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    dtstart_str = start_ist.strftime("%Y%m%dT%H%M%S")
    dtend_str = end_ist.strftime("%Y%m%dT%H%M%S")

    summary = f"Appointment: {provider_name}" + (f" ({department})" if department else "")
    location_parts = [hospital]
    if room:
        location_parts.append(room)
    elif department:
        location_parts.append(department)
    location = ", ".join(location_parts)

    desc_lines = [
        f"Booking ID: {booking_id}",
        f"Patient: {booking.get('patient_name', '')}",
        f"QR Check-In Pass: {qr_url}",
    ]
    if prep_note:
        desc_lines.append(f"Prep Note: {prep_note}")
    description = "\n".join(desc_lines)

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Gavion Vaani//Sahyadri Hospital//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VTIMEZONE",
        "TZID:Asia/Kolkata",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0530",
        "TZOFFSETTO:+0530",
        "TZNAME:IST",
        "END:STANDARD",
        "END:VTIMEZONE",
        "BEGIN:VEVENT",
        f"UID:{booking_id}@gavion-vaani.local",
        f"DTSTAMP:{dtstamp_utc}",
        f"DTSTART;TZID=Asia/Kolkata:{dtstart_str}",
        f"DTEND;TZID=Asia/Kolkata:{dtend_str}",
        f"SUMMARY:{_escape_ics_text(summary)}",
        f"LOCATION:{_escape_ics_text(location)}",
        f"DESCRIPTION:{_escape_ics_text(description)}",
        "STATUS:CONFIRMED",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def _insert_google_calendar_event(booking: dict[str, Any]) -> dict[str, Any]:
    """Optional Google Calendar API hook (google-api-python-client) using Asia/Kolkata timezone."""
    creds_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if not creds_path or not os.path.exists(creds_path):
        raise FileNotFoundError("GOOGLE_APPLICATION_CREDENTIALS is not configured.")

    from google.oauth2 import service_account  # type: ignore[import-not-found]
    from googleapiclient.discovery import build  # type: ignore[import-not-found]

    creds = service_account.Credentials.from_service_account_file(
        creds_path,
        scopes=["https://www.googleapis.com/auth/calendar.events"],
    )
    service = build("calendar", "v3", credentials=creds, cache_discovery=False)

    start_ist, end_ist = _parse_slot_datetimes(
        str(booking.get("date", "2026-12-19")),
        str(booking.get("time", "12:00")),
    )
    booking_id = str(booking.get("booking_id", ""))
    calendar_id = os.getenv("GOOGLE_CALENDAR_ID", "primary")
    event_body = {
        "summary": f"Appointment: {booking.get('provider_name', '')}",
        "location": f"{booking.get('hospital') or app_config.HOSPITAL_NAME}, {booking.get('room') or booking.get('department', '')}",
        "description": f"Booking ID: {booking_id}\nQR Pass: /qr/{booking_id}",
        "start": {"dateTime": start_ist.isoformat(), "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": end_ist.isoformat(), "timeZone": "Asia/Kolkata"},
    }
    created = service.events().insert(calendarId=calendar_id, body=event_body).execute()
    return {
        "synced": True,
        "mode": "google_calendar",
        "event_id": created.get("id"),
        "html_link": created.get("htmlLink"),
        "ics_url": f"/booking/{booking_id}/ics",
    }


def create_calendar_event(booking: dict[str, Any]) -> dict[str, Any]:
    """Sync booking to Google Calendar when enabled, or return .ics download fallback."""
    booking_id = str(booking.get("booking_id", ""))
    ics_url = f"/booking/{booking_id}/ics"

    if not app_config.GOOGLE_CALENDAR_ENABLED:
        return {
            "synced": False,
            "mode": "ics_fallback",
            "ics_url": ics_url,
        }

    try:
        return _insert_google_calendar_event(booking)
    except Exception as exc:
        return {
            "synced": False,
            "mode": "ics_fallback",
            "ics_url": ics_url,
            "detail": str(exc),
        }
