"""
Check appointment availability via the existing Brave tab.

Instead of opening new CDP tabs (which Cloudflare detects as automation),
we reload the appointment page tab that the user left open during login.
Cloudflare sees a legitimate, human-established browser session.
"""
import time
import json
import re
from pathlib import Path
from loguru import logger
from playwright.sync_api import sync_playwright

from ..browser.session import _is_debug_port_open

CDP_URL = "http://localhost:9222"
APPT_DOMAINS = ("tlscontact.com",)

_NO_SLOT_TEXT = [
    "aucun cr", "aucun rendez-vous", "pas de cr",
    "no appointment", "no slot", "complet", "indisponible",
    "currently unavailable", "no available",
]
_SLOT_TEXT = [
    "lectionnez une date", "hoisissez un cr",
    "disponible", "select a date", "choose a slot",
]


def check_via_brave(config: dict) -> tuple[bool | None, str]:
    """
    Reload the appointment page in the existing Brave tab and parse availability.
    Avoids opening new tabs (which Cloudflare flags as automation).
    """
    if not _is_debug_port_open():
        return None, "brave_not_running"

    appt_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=8000)
            context = browser.contexts[0]

            # Find the appointment tab (or fall back to creating one if none exists)
            page = _find_appt_page(context, appt_url)
            new_tab_created = page is None
            if page is None:
                page = context.new_page()
                try:
                    page.add_init_script(
                        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
                    )
                except Exception:
                    pass

            try:
                if new_tab_created:
                    page.goto(appt_url, wait_until="domcontentloaded", timeout=20000)
                else:
                    page.reload(wait_until="domcontentloaded", timeout=20000)
            except Exception:
                pass  # read whatever loaded so far

            # Wait for Cloudflare JS challenge to solve (if present).
            # CF's "Just a moment" page runs JS then redirects; give it up to 12s.
            deadline = time.time() + 12
            time.sleep(2)
            while time.time() < deadline:
                final_url = page.url
                snippet = page.content()[:2000].lower()
                if "just a moment" not in snippet and "__cf_chl" not in final_url:
                    break
                time.sleep(1.5)

            content = page.content()
            final_url = page.url

            if new_tab_created:
                try:
                    page.close()
                except Exception:
                    pass

            browser.close()

        return _parse_html(content, final_url)

    except Exception as e:
        logger.warning(f"CDP check failed: {e}")
        return None, f"cdp_error: {str(e)[:80]}"


def _find_appt_page(context, appt_url: str):
    """Return an existing page that's already on the appointment URL (or a TLS page)."""
    pages = context.pages
    # Prefer exact URL match
    for page in pages:
        try:
            if appt_url.split("?")[0] in page.url:
                return page
        except Exception:
            pass
    # Fallback: any TLS page
    for page in pages:
        try:
            if any(d in page.url for d in APPT_DOMAINS):
                return page
        except Exception:
            pass
    return None


def _parse_html(html: str, final_url: str = "") -> tuple[bool | None, str]:
    if any(kw in final_url.lower() for kw in ["login", "signin", "register"]):
        return None, "session_expired"

    lower = html.lower()

    if "just a moment" in lower or "__cf_chl" in final_url:
        return None, "cloudflare_blocked"

    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.DOTALL
    )
    if match:
        try:
            data = json.loads(match.group(1))
            result = _scan_nextjs(data)
            if result is not None:
                return result
        except json.JSONDecodeError:
            pass

    for phrase in _NO_SLOT_TEXT:
        if phrase in lower:
            return False, f"text: {phrase}"

    for phrase in _SLOT_TEXT:
        if phrase in lower:
            return True, f"text: {phrase}"

    logger.debug(f"Ambiguous content. URL={final_url}  size={len(html)}")
    return None, "ambiguous"


def _scan_nextjs(data, depth: int = 0) -> tuple[bool, str] | None:
    if depth > 10:
        return None
    if isinstance(data, dict):
        for key, val in data.items():
            key_lower = key.lower()
            if key_lower in ("available", "disponible", "isavailable", "hasslots", "hasavailability"):
                if isinstance(val, bool):
                    return val, f"nextjs.{key}={val}"
            if key_lower in ("slots", "availabledates", "availabilities", "dates", "timeslots"):
                if isinstance(val, list):
                    return (True, f"nextjs.{key}[{len(val)}]") if val else (False, f"nextjs.{key}=[]")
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
