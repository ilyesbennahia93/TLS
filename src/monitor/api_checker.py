"""
Fetches the appointment page and parses availability from the embedded
Next.js __NEXT_DATA__ JSON (TLS uses SSR — no separate API endpoint).
"""

import json
import re
import time
import random
from pathlib import Path
from loguru import logger
from curl_cffi import requests  # Chrome TLS fingerprint — bypasses Cloudflare

API_TEMPLATE_FILE = Path("data/api_template.json")
SESSION_FILE = Path("data/session.json")

_NO_SLOT_TEXT = [
    "aucun créneau", "aucun rendez-vous", "pas de créneau",
    "no appointment", "no slot", "complet", "indisponible",
    "currently unavailable", "no available",
]
_SLOT_TEXT = [
    "sélectionnez une date", "choisissez un créneau",
    "créneaux disponibles", "select a date", "choose a slot",
]


def check_via_api() -> tuple[bool | None, str]:
    """
    Returns:
      (True,  reason)  — slots available
      (False, reason)  — no slots
      (None,  reason)  — inconclusive / session issue
    """
    if not API_TEMPLATE_FILE.exists():
        return None, "no_template"

    template = json.loads(API_TEMPLATE_FILE.read_text(encoding="utf-8"))
    cookies = _load_cookies()

    if not cookies:
        return None, "no_cookies"

    time.sleep(random.uniform(1.5, 4.0))

    try:
        resp = requests.get(
            template["url"],
            headers=template.get("headers", {}),
            cookies=cookies,
            timeout=20,
            allow_redirects=True,
            impersonate="chrome120",  # mimic Chrome's TLS fingerprint
        )
    except Exception as e:
        logger.warning(f"Request failed: {e}")
        return None, f"network_error: {e}"

    logger.debug(f"HTTP {resp.status_code}  {len(resp.content)} bytes  url={resp.url}")

    if resp.status_code == 403:
        # Distinguish Cloudflare challenge from a real auth 403
        if "just a moment" in resp.text.lower() or "__cf_chl" in resp.url:
            return None, "cloudflare_blocked"
        return None, "session_expired"
    if resp.status_code == 401:
        return None, "session_expired"

    if resp.status_code == 429:
        logger.warning("Rate limited (429)")
        return None, "rate_limited"

    if resp.status_code != 200:
        return None, f"http_{resp.status_code}"

    # Redirected to login?
    if any(kw in resp.url.lower() for kw in ["login", "signin", "auth", "register"]):
        return None, "session_expired"

    return _parse_html(resp.text)


def _parse_html(html: str) -> tuple[bool | None, str]:
    """Try Next.js __NEXT_DATA__ first, then fall back to plain text scan."""

    # ── Next.js embedded JSON ────────────────────────────────────────────────
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(1))
            result = _scan_nextjs(data)
            if result is not None:
                return result
            logger.debug("__NEXT_DATA__ found but no clear availability signal")
        except json.JSONDecodeError:
            logger.debug("Could not parse __NEXT_DATA__ JSON")

    # ── Plain text scan ──────────────────────────────────────────────────────
    lower = html.lower()

    for phrase in _NO_SLOT_TEXT:
        if phrase in lower:
            return False, f"text: {phrase}"

    for phrase in _SLOT_TEXT:
        if phrase in lower:
            return True, f"text: {phrase}"

    # Log a snippet for debugging if we can't determine
    snippet = html[html.lower().find("appointment") - 100 : html.lower().find("appointment") + 200] if "appointment" in lower else html[:300]
    logger.warning(f"Ambiguous page content. Snippet: {snippet[:200]}")
    return None, "ambiguous"


def _scan_nextjs(data, depth: int = 0) -> tuple[bool, str] | None:
    """Recursively walk Next.js page props looking for slot/availability keys."""
    if depth > 10:
        return None

    if isinstance(data, dict):
        for key, val in data.items():
            key_lower = key.lower()

            # Boolean availability flags
            if key_lower in ("available", "disponible", "isavailable", "hasslots", "hasavailability"):
                if isinstance(val, bool):
                    return val, f"nextjs.{key}={val}"

            # Lists of slots/dates
            if key_lower in ("slots", "availabledates", "availabilities", "dates", "créneaux", "timeslots"):
                if isinstance(val, list):
                    return (True, f"nextjs.{key}[{len(val)}]") if val else (False, f"nextjs.{key}=[]")
                if isinstance(val, int):
                    return (True, f"nextjs.{key}={val}") if val > 0 else (False, f"nextjs.{key}=0")

            # Count fields
            if key_lower in ("count", "total", "availablecount", "nbdisponible", "nb_disponible"):
                if isinstance(val, int):
                    return (True, f"nextjs.{key}={val}") if val > 0 else (False, f"nextjs.{key}=0")

            # Recurse into nested objects
            if isinstance(val, (dict, list)):
                result = _scan_nextjs(val, depth + 1)
                if result is not None:
                    return result

    elif isinstance(data, list):
        for item in data:
            result = _scan_nextjs(item, depth + 1)
            if result is not None:
                return result

    return None


_TLS_DOMAINS = {"tlscontact.com", "visas-be.tlscontact.com", "auth.visas-be.tlscontact.com"}

def _load_cookies() -> dict:
    if not SESSION_FILE.exists():
        return {}
    try:
        raw = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        filtered = {
            c["name"]: c["value"] for c in raw
            if any(d in c.get("domain", "") for d in _TLS_DOMAINS)
        }
        logger.debug(f"Using {len(filtered)} TLS cookies: {list(filtered.keys())}")
        return filtered
    except Exception as e:
        logger.warning(f"Could not load cookies: {e}")
        return {}
