"""Optional, env-gated Firebase Authentication with ADC, REST lookup, and demo fallback."""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
from fastapi import HTTPException

import app.config as app_config

_FIREBASE_APP: Any = None


def get_firebase_app() -> Any | None:
    """Lazy-initialize and return the Firebase Admin app using JSON cert or ADC."""
    global _FIREBASE_APP
    if _FIREBASE_APP is not None:
        return _FIREBASE_APP

    try:
        import firebase_admin  # type: ignore[import-not-found]
        from firebase_admin import credentials  # type: ignore[import-not-found]
    except ImportError:
        return None

    try:
        _FIREBASE_APP = firebase_admin.get_app()
        return _FIREBASE_APP
    except ValueError:
        pass

    cred_path = (
        app_config.FIREBASE_CREDENTIALS_PATH
        or os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    )
    options = {"projectId": app_config.FIREBASE_PROJECT_ID} if app_config.FIREBASE_PROJECT_ID else None

    try:
        if cred_path and os.path.exists(cred_path):
            cred = credentials.Certificate(cred_path)
            _FIREBASE_APP = firebase_admin.initialize_app(cred, options=options)
        else:
            # No JSON key required: uses Application Default Credentials (ADC)
            _FIREBASE_APP = firebase_admin.initialize_app(options=options)
        return _FIREBASE_APP
    except Exception:
        return None


def _verify_token_via_rest(id_token: str) -> dict[str, Any]:
    """Verify a Firebase ID token via Identity Toolkit REST API using FIREBASE_WEB_API_KEY."""
    api_key = app_config.FIREBASE_WEB_API_KEY or os.getenv("FIREBASE_WEB_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=401,
            detail="FIREBASE_WEB_API_KEY is not configured for REST token verification.",
        )

    url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={api_key}"
    try:
        resp = httpx.post(url, json={"idToken": id_token}, timeout=5.0)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=401,
            detail=f"Firebase token lookup failed: {exc}",
        ) from exc

    if resp.status_code != 200:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired Firebase ID token.",
        )

    users = resp.json().get("users") or []
    if not users:
        raise HTTPException(status_code=401, detail="Firebase token did not match a user.")

    user = users[0]
    uid = str(user.get("localId") or "")
    email = user.get("email")
    name = user.get("displayName") or email or uid
    return {
        "uid": uid,
        "email": email,
        "name": name,
        "auth_mode": "firebase",
    }


def _demo_user_payload(x_demo_user: str | None) -> dict[str, Any]:
    raw_uid = (x_demo_user or "").strip()
    uid = re.sub(r"[^a-zA-Z0-9_.\-]", "", raw_uid) or "demo_user_om"
    display_name = "Om Badgujar" if uid == "demo_user_om" else uid
    return {
        "uid": uid,
        "email": f"{uid}@demo.local",
        "name": display_name,
        "auth_mode": "demo",
    }


def get_current_user(
    authorization: str | None = None,
    x_demo_user: str | None = None,
) -> dict[str, Any]:
    """Resolve the current user from Firebase ID token (ADC or REST lookup) or demo fallback."""
    if not app_config.ENABLE_FIREBASE:
        return _demo_user_payload(x_demo_user)

    if not authorization or not authorization.strip().lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization: Bearer <idToken> header.",
        )

    id_token = authorization.strip().split(" ", 1)[1].strip()
    if not id_token:
        raise HTTPException(status_code=401, detail="Empty Firebase ID token.")

    # 1. Try Firebase Admin SDK (with JSON cert or Application Default Credentials)
    fb_app = get_firebase_app()
    if fb_app is not None:
        try:
            from firebase_admin import auth as fb_auth  # type: ignore[import-not-found]

            decoded = fb_auth.verify_id_token(id_token, app=fb_app)
            uid = str(decoded.get("uid") or "")
            email = decoded.get("email")
            name = decoded.get("name") or email or uid
            return {
                "uid": uid,
                "email": email,
                "name": name,
                "auth_mode": "firebase",
            }
        except Exception as admin_exc:
            # Fall back to Firebase Auth REST API when FIREBASE_WEB_API_KEY is available
            api_key = app_config.FIREBASE_WEB_API_KEY or os.getenv("FIREBASE_WEB_API_KEY", "").strip()
            if api_key:
                return _verify_token_via_rest(id_token)
            raise HTTPException(
                status_code=401,
                detail=f"Invalid or expired Firebase ID token: {admin_exc}",
            ) from admin_exc

    # 2. Fallback to Firebase Auth REST API (no service-account JSON key needed)
    return _verify_token_via_rest(id_token)


def resolve_optional_user(
    token: str | None = None,
    x_demo_user: str | None = None,
) -> dict[str, Any] | None:
    """Best-effort user resolution for WebSocket/chat connections (returns None if auth fails)."""
    if not app_config.ENABLE_FIREBASE:
        return _demo_user_payload(x_demo_user)
    if not token:
        return None
    try:
        return get_current_user(authorization=f"Bearer {token}", x_demo_user=x_demo_user)
    except HTTPException:
        return None
