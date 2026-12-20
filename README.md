# Gavion Vaani

**24×7 Multilingual AI Voice Front-Desk Coordinator** for **Sahyadri Multi-Specialty Hospital, Pune**.

Gavion Vaani handles live phone-style voice calls (`gemini-4-live` over WebSocket) and text chat fallback (`gemini-helium`), speaking naturally across **Marathi, Hindi, English, Hinglish, and Minglish** while grounding every doctor, radiology scan, time slot, queue position, and booking in deterministic backend logic.

---

## Key Features

- **5-Way Multilingual Voice & Chat (`gemini-4-live` + `gemini-helium`)**:
  - Real-time 16 kHz PCM in / 24 kHz PCM out browser voice bridge (`/ws/voice`) with barge-in support and a gated telephony stub (`/ws/telephony`).
  - Automatic caller language locking (`reply_language`) across tool calls, feminine Marathi/Hindi/Minglish/Hinglish receptionist persona, and emergency **108 / Emergency Department** triage for red-flag symptoms.
- **Deterministic Slot & Capacity Engine (`app/scheduler.py`)**:
  - **Rolling 7-Day IST Window** anchored to `Asia/Kolkata` midnight with on-demand slot auto-provisioning.
  - **Morning / Noon / Evening Bucket Negotiation**: negotiates open same-day buckets before spilling over to the next working day.
  - **Multi-Patient Shared Windows**: default `capacity=4` per doctor slot (10–15 min/patient) with `queue_position`, `patients_ahead`, and `remaining_spots`; radiology scans default to `capacity=1`.
  - **Doctor Leave / Holiday Handling**: `ON_LEAVE` / `PROVIDER_ON_LEAVE` blocking and automatic spillover to the next available working day.
  - **Multilingual Symptom Triage & Strict Intake**: matches Marathi/Hindi/English/Hinglish/Minglish symptoms while never conflating radiology scans with specialist doctor consultations, and validates 10-digit Indian mobile numbers immediately.
- **Guardrails (`app/guardrails.py`)**:
  - Pre-LLM prompt-injection & PII-exfiltration detection (EN/HI/MR).
  - Post-LLM redaction of API keys, tokens, and other patients' phone numbers/booking IDs.
- **Digital Ticket, QR Check-In & `.ics` Calendar**:
  - Unique `GV-2026-XXXX` Booking IDs, signed PNG QR passes (`GET /qr/{booking_id}`), idempotent check-in (`POST /checkin/{booking_id}`), WhatsApp/SMS preview (`app/notifier.py`), and RFC 5545 `.ics` download (`GET /booking/{booking_id}/ics`).
- **Optional Firebase Auth & Patient Visit Memory (`app/firebase_auth.py`, `app/patient_memory.py`)**:
  - Env-gated Firebase Auth (supports ADC or REST `accounts:lookup` with `FIREBASE_WEB_API_KEY`, no service-account JSON key required) and Firestore `users/{uid}/appointments/{booking_id}` with automatic `data/user_history.json` fallback.
  - **My Visits & Prescriptions** drawer on `/book` + **Complete & Add Prescription** workflow on `/hospital`.
- **Isolated Portals & Staff Auth**:
  - `/` — Hospital landing page (`static/landing.html`) with live availability preview.
  - `/book` — Voice-first patient booking stage (`static/index.html`) + collapsed **Diagnostics / Text** drawer.
  - `/hospital` — Staff Command Center (`static/hospital.html`) protected by a 7-day HttpOnly session cookie (`/hospital/login`), featuring a 7-day rolling strip, clickable doctor day-schedule drawer, QR/ID check-in, masked phone numbers, and prescription completion.

---

## Project Structure

```text
GavionVaani/
├── app/
│   ├── main.py            # FastAPI routes, /chat, /ws/voice, /hospital auth, QR & .ics endpoints
│   ├── config.py          # Environment-driven configuration
│   ├── scheduler.py       # Slot engine, buckets, capacity, rolling IST week, leave, triage & intake
│   ├── prompts.py         # SYSTEM_PROMPT and live/chat instruction builders
│   ├── guardrails.py      # Pre-LLM injection detection & post-LLM PII/secret redaction
│   ├── voice_bridge.py    # AudioChannel, BrowserWebSocketChannel, TelephonyChannel, gemini-4-live bridge
│   ├── notifier.py        # WhatsApp/SMS preview & provider hook (ENABLE_WHATSAPP)
│   ├── calendar_sync.py   # Google Calendar hook & RFC 5545 .ics generator
│   ├── firebase_auth.py   # Keyless Firebase Auth (ADC / REST) & demo fallback
│   └── patient_memory.py  # Per-user appointment & prescription store (Firestore / JSON fallback)
├── data/
│   └── seed_data.json     # Doctors, radiology modalities, symptom tags, aliases & initial slots
├── static/
│   ├── landing.html       # Hospital landing page (/)
│   ├── index.html         # Voice-first patient booking stage (/book)
│   ├── hospital.html      # Staff Command Center (/hospital)
│   └── hospital_login.html# Staff login page (/hospital/login)
├── tests/                 # Pytest suite
├── .env.example           # Example environment variables
└── requirements.txt       # Python dependencies
```

---

## Quick Start

1. **Create & activate a virtual environment, then install dependencies:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

2. **Configure environment variables:**
   ```bash
   cp .env.example .env
   ```
   Add your `GEMINI_API_KEY` in `.env`. Optional flags default to demo-safe `false` modes.

3. **Run the server:**
   ```bash
   uvicorn app.main:app --reload
   ```

4. **Open in browser:**
   - **Landing Page:** `http://127.0.0.1:8000/`
   - **Patient Voice Booking:** `http://127.0.0.1:8000/book`
   - **Hospital Command Center:** `http://127.0.0.1:8000/hospital` (default demo login: `admin` / `admin`)

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | `""` | Gemini API key for `gemini-4-live` and `gemini-helium` |
| `HOSPITAL_NAME` | `"Sahyadri Multi-Specialty Hospital, Pune"` | Display name across portals and invites |
| `ENABLE_TELEPHONY` | `false` | Enables `/ws/telephony` 8 kHz μ-law stream |
| `ENABLE_WHATSAPP` | `false` | Enables live WhatsApp/SMS provider hook (otherwise demo preview) |
| `GOOGLE_CALENDAR_ENABLED` | `false` | Enables Google Calendar API sync (otherwise `.ics` fallback) |
| `ENABLE_FIREBASE` | `false` | Enables Firebase Auth & Firestore (otherwise `demo_user_om` + JSON fallback) |
| `FIREBASE_PROJECT_ID` | `geminisprints26pnq-4852` | Firebase project ID |
| `FIREBASE_WEB_API_KEY` | `""` | Firebase Web API key (also used for REST token verification) |
| `FIREBASE_CREDENTIALS_PATH` | `""` | Optional service-account JSON path (uses ADC/REST if blank) |
| `DEMO_SEED_HISTORY` | `true` | Auto-seeds 2 completed visits with prescriptions on first login |
| `HOSPITAL_ADMIN_USER` | `admin` | Username for `/hospital/login` |
| `HOSPITAL_ADMIN_PASS` | `admin` | Password for `/hospital/login` |
| `HOSPITAL_SESSION_SECRET` | *(built-in fallback)* | HMAC secret for 7-day `hospital_session` cookie |

---

## Running Tests

```bash
.venv/bin/pytest tests/ -q
```

---

## Deploy to Google Cloud Run

The container listens on `$PORT` (default `8080`), includes `tzdata` for `Asia/Kolkata` rolling dates, and uses Application Default Credentials (no service-account JSON key file needed).

1. **Authenticate & set your project:**
   ```bash
   gcloud auth login
   gcloud config set project geminisprints26pnq-4852
   ```

2. **Deploy directly from source (Mumbai `asia-south1`, closest to Pune):**
   ```bash
   gcloud run deploy gavion-vaani \
     --source . \
     --region asia-south1 \
     --platform managed \
     --allow-unauthenticated \
     --timeout=3600 \
     --session-affinity \
     --set-env-vars "ENABLE_FIREBASE=true,FIREBASE_PROJECT_ID=geminisprints26pnq-4852,DEMO_SEED_HISTORY=true,HOSPITAL_ADMIN_USER=admin" \
     --set-secrets "GEMINI_API_KEY=GEMINI_API_KEY:latest,FIREBASE_WEB_API_KEY=FIREBASE_WEB_API_KEY:latest,HOSPITAL_ADMIN_PASS=HOSPITAL_ADMIN_PASS:latest,HOSPITAL_SESSION_SECRET=HOSPITAL_SESSION_SECRET:latest"
   ```

   > **Tip:** `--timeout=3600` and `--session-affinity` keep `/ws/voice` WebSocket sessions and in-memory slot/booking state sticky on a single instance during demos. For quick testing without Secret Manager, you can pass secrets via `--set-env-vars` instead of `--set-secrets`.


