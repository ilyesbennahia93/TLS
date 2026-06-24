import json
import random
from pathlib import Path
from playwright.sync_api import sync_playwright, BrowserContext, Page
from playwright_stealth import Stealth
from loguru import logger

_stealth = Stealth()

SESSION_FILE = Path("data/session.json")
PROFILE_DIR = Path("data/browser_profile")        # fallback profile
REAL_BRAVE_PROFILE = Path.home() / "AppData" / "Local" / "BraveSoftware" / "Brave-Browser" / "User Data" / "Default"

BRAVE_PATH = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"

_REALISTIC_VIEWPORTS = [
    {"width": 1280, "height": 800},
    {"width": 1366, "height": 768},
    {"width": 1440, "height": 900},
    {"width": 1920, "height": 1080},
]

_USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Brave/1.66",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Brave/1.65",
]


class _BrowserHandle:
    """Wraps a persistent context so callers can still call browser.close()."""
    def __init__(self, context: BrowserContext):
        self._context = context

    def close(self):
        self._context.close()


def create_browser_context(playwright, headless: bool = False, slow_mo: int = 80):
    """
    Uses the real Brave profile if it exists (has Cloudflare clearance + logged-in session).
    Falls back to our own persistent profile if the real one is unavailable.
    Brave must be fully closed when this is called.
    """
    brave = Path(BRAVE_PATH)
    executable = str(brave) if brave.exists() else None

    if REAL_BRAVE_PROFILE.exists():
        profile_dir = str(REAL_BRAVE_PROFILE.parent)  # "User Data" dir, not "Default"
        logger.debug("Using real Brave profile (has Cloudflare cookies)")
    else:
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        profile_dir = str(PROFILE_DIR)
        logger.debug("Using fallback profile")

    context = playwright.chromium.launch_persistent_context(
        profile_dir,
        executable_path=executable,
        headless=headless,
        slow_mo=slow_mo,
        viewport=random.choice(_REALISTIC_VIEWPORTS),
        locale="fr-FR",
        timezone_id="Africa/Tunis",
        accept_downloads=False,
        extra_http_headers={
            "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
        },
        args=[
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--disable-infobars",
        ],
    )

    return _BrowserHandle(context), context


def make_stealth_page(context: BrowserContext) -> Page:
    page = context.new_page()
    _stealth.use_sync(page)
    return page


def save_session(context: BrowserContext):
    """Extracts all cookies (including cf_clearance) for the HTTP checker."""
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    cookies = context.cookies()
    SESSION_FILE.write_text(json.dumps(cookies, indent=2), encoding="utf-8")
    names = [c["name"] for c in cookies]
    logger.info(f"Session saved: {len(cookies)} cookies — {names}")


def session_exists() -> bool:
    return SESSION_FILE.exists() and SESSION_FILE.stat().st_size > 10
