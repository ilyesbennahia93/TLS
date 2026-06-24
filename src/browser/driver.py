import json
from pathlib import Path
from playwright.sync_api import BrowserContext
from loguru import logger

SESSION_FILE = Path("data/session.json")


def save_session(context: BrowserContext):
    """Extracts all cookies (including cf_clearance) for the HTTP checker."""
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    cookies = context.cookies()
    SESSION_FILE.write_text(json.dumps(cookies, indent=2), encoding="utf-8")
    names = [c["name"] for c in cookies]
    logger.info(f"Session saved: {len(cookies)} cookies — {names}")


def session_exists() -> bool:
    return SESSION_FILE.exists() and SESSION_FILE.stat().st_size > 10
