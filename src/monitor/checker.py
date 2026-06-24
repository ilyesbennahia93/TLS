import time
import random
from datetime import datetime
from pathlib import Path
from playwright.sync_api import Page
from loguru import logger

SCREENSHOT_DIR = Path("data/screenshots")

# French/English text that means "no slots available"
_NO_SLOT_TEXT = [
    "aucun créneau",
    "aucun rendez-vous",
    "pas de rendez-vous",
    "pas de créneaux",
    "no appointment",
    "no available",
    "complet",
    "indisponible",
    "fermé",
    "currently unavailable",
    "no slots",
]

# Text that clearly means slots ARE available
_SLOT_AVAILABLE_TEXT = [
    "sélectionnez une date",
    "choisissez un créneau",
    "créneaux disponibles",
    "rendez-vous disponible",
    "select a date",
    "choose a slot",
]

# CSS selectors for calendar days that are clickable / enabled
_AVAILABLE_DAY_SELECTORS = [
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


def check_availability_browser(page: Page, config: dict) -> tuple[bool | None, str]:
    return check_availability(page, config)


def check_availability(page: Page, config: dict) -> tuple[bool | None, str]:
    """
    Navigate to the appointment page and detect availability.
    Returns (is_available, reason_string).
    """
    appointment_url = config["tls"].get("appointment_url", "").strip()
    if not appointment_url:
        logger.error("appointment_url not set in config.yaml — run 'python main.py login' first")
        return False, "appointment_url not configured"

    try:
        page.goto(appointment_url, wait_until="networkidle", timeout=30000)
    except Exception as e:
        logger.warning(f"Page load timeout/error: {e} — retrying with domcontentloaded")
        try:
            page.goto(appointment_url, wait_until="domcontentloaded", timeout=20000)
        except Exception as e2:
            return False, f"Navigation failed: {e2}"

    # Human-like pause after load
    time.sleep(random.uniform(2.5, 5.0))

    _take_screenshot(page)

    # Check if we got redirected to login (session expired)
    current_url = page.url.lower()
    if any(kw in current_url for kw in ["login", "signin", "register", "auth"]):
        logger.warning("Redirected to login page — session may have expired")
        return False, "SESSION_EXPIRED"

    content = page.content().lower()

    # Hard no: page explicitly says nothing is available
    for phrase in _NO_SLOT_TEXT:
        if phrase in content:
            logger.debug(f"No-slot indicator found: '{phrase}'")
            return False, f"text match: {phrase}"

    # Hard yes: page explicitly says slots are available
    for phrase in _SLOT_AVAILABLE_TEXT:
        if phrase in content:
            logger.info(f"Slot-available indicator found: '{phrase}'")
            return True, f"text match: {phrase}"

    # DOM check: look for any clickable calendar day
    for selector in _AVAILABLE_DAY_SELECTORS:
        try:
            elements = page.query_selector_all(selector)
            visible = [el for el in elements if el.is_visible()]
            if visible:
                logger.info(f"Found {len(visible)} available day element(s) via '{selector}'")
                return True, f"DOM selector: {selector} ({len(visible)} elements)"
        except Exception:
            continue

    # Ambiguous — couldn't determine clearly
    logger.debug("Could not determine availability — no clear signal found")
    return False, "no clear signal"


def _take_screenshot(page: Page):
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
    """Keep only the last N screenshots to avoid filling disk."""
    files = sorted(SCREENSHOT_DIR.glob("check_*.png"), key=lambda f: f.stat().st_mtime)
    for old in files[:-keep]:
        old.unlink(missing_ok=True)
