"""
Check appointment availability via the existing Brave tab.

Instead of opening new CDP tabs (which Cloudflare detects as automation),
we reload the appointment page tab that the user left open during login.
Cloudflare sees a legitimate, human-established browser session.
"""
import time
from datetime import datetime
from pathlib import Path
from loguru import logger
from playwright.sync_api import sync_playwright

from ..browser.session import _is_debug_port_open
from .parser import parse_html

CDP_URL = "http://localhost:9222"
APPT_DOMAINS = ("tlscontact.com",)
SCREENSHOT_DIR = Path("data/screenshots")

_DOM_AVAILABLE_SELECTORS = [
    "td.available",
    "td.open",
    "div.available",
    "button.available",
    ".calendar-day:not(.disabled):not(.full):not(.unavailable):not(.past)",
    "[data-available='true']",
    "[data-status='available']",
    ".slot:not(.disabled)",
    ".timeslot:not(.disabled)",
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
                pass

            # Wait for Cloudflare JS challenge to resolve
            deadline = time.time() + 12
            time.sleep(2)
            while time.time() < deadline:
                final_url = page.url
                snippet = page.content()[:2000].lower()
                if "just a moment" not in snippet and "__cf_chl" not in final_url:
                    break
                time.sleep(1.5)

            _take_screenshot(page)

            content = page.content()
            final_url = page.url

            # Primary: __NEXT_DATA__ JSON + text scan
            result = parse_html(content, final_url)

            # If still ambiguous, try live DOM selector scan as last resort
            if result[0] is None and result[1] == "ambiguous":
                dom_result = _dom_scan(page)
                if dom_result is not None:
                    result = dom_result

            if new_tab_created:
                try:
                    page.close()
                except Exception:
                    pass

            browser.close()

        return result

    except Exception as e:
        logger.warning(f"CDP check failed: {e}")
        return None, f"cdp_error: {str(e)[:80]}"


def _find_appt_page(context, appt_url: str):
    """Return an existing page that's already on the appointment URL (or a TLS page)."""
    pages = context.pages
    for page in pages:
        try:
            if appt_url.split("?")[0] in page.url:
                return page
        except Exception:
            pass
    for page in pages:
        try:
            if any(d in page.url for d in APPT_DOMAINS):
                return page
        except Exception:
            pass
    return None


def _dom_scan(page) -> tuple[bool, str] | None:
    """Check for visible clickable slot/calendar elements on the live page."""
    for selector in _DOM_AVAILABLE_SELECTORS:
        try:
            elements = page.query_selector_all(selector)
            visible = [el for el in elements if el.is_visible()]
            if visible:
                return True, f"dom: {selector} ({len(visible)} elements)"
        except Exception:
            continue
    return None


def _take_screenshot(page):
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = SCREENSHOT_DIR / f"check_{ts}.png"
    try:
        page.screenshot(path=str(path), full_page=False)
        logger.debug(f"Screenshot saved: {path.name}")
        _prune_old_screenshots()
    except Exception as e:
        logger.warning(f"Screenshot failed: {e}")


def _prune_old_screenshots(keep: int = 20):
    files = sorted(SCREENSHOT_DIR.glob("check_*.png"), key=lambda f: f.stat().st_mtime)
    for old in files[:-keep]:
        old.unlink(missing_ok=True)
