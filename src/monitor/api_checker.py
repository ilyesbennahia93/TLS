"""
Fetches the appointment page and parses availability from the embedded
Next.js __NEXT_DATA__ JSON (TLS uses SSR — no separate API endpoint).
"""

import json
import time
import random
from pathlib import Path
from loguru import logger
from curl_cffi import requests  # Chrome TLS fingerprint — bypasses Cloudflare

from .parser import parse_html

API_TEMPLATE_FILE = Path("data/api_template.json")
SESSION_FILE = Path("data/session.json")

_TLS_DOMAINS = {"tlscontact.com", "visas-be.tlscontact.com", "auth.visas-be.tlscontact.com"}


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
            impersonate="chrome120",
        )
    except Exception as e:
        logger.warning(f"Request failed: {e}")
        return None, f"network_error: {e}"

    logger.debug(f"HTTP {resp.status_code}  {len(resp.content)} bytes  url={resp.url}")

    if resp.status_code == 403:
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

    if any(kw in resp.url.lower() for kw in ["login", "signin", "auth", "register"]):
        return None, "session_expired"

    return parse_html(resp.text, resp.url)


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
