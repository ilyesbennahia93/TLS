"""
Automated re-login for the existing Brave tab when Keycloak session expires.
Fills the TLS/Keycloak login form and navigates back to the appointment page.
The Keycloak login page is NOT behind Cloudflare, so automation is safe there.
"""
import time
from loguru import logger
from playwright.sync_api import sync_playwright, Page

CDP_URL = "http://localhost:9222"


def auto_login_tab(config: dict) -> bool:
    """
    Connect to Brave via CDP, find the tab on the login/auth page,
    fill credentials, and navigate back to the appointment page.
    Returns True if login succeeded.
    """
    creds = config.get("tls_credentials", {})
    username = creds.get("username", "").strip()
    password = creds.get("password", "").strip()

    if not username or not password:
        logger.warning("No tls_credentials in config.yaml — cannot auto-login")
        return False

    appt_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=8000)
            context = browser.contexts[0]

            # Find the tab that landed on a login/auth page
            login_page = _find_login_page(context)
            if login_page is None:
                # No login page found — check if appointment tab still works
                logger.debug("No login page found — session may still be valid")
                browser.close()
                return True

            logger.info(f"Login page detected: {login_page.url}")
            success = _fill_and_submit(login_page, username, password, appt_url)

            if success:
                # Save the refreshed session cookies
                from .driver import save_session
                save_session(context)
                logger.success("Auto-login complete — session refreshed")

            browser.close()
            return success

    except Exception as e:
        logger.error(f"Auto-login failed: {e}")
        return False


def _find_login_page(context) -> Page | None:
    """Return the first page whose URL contains a login/auth path."""
    for page in context.pages:
        try:
            url = page.url.lower()
            if any(kw in url for kw in ("login", "signin", "/auth/", "keycloak")):
                return page
        except Exception:
            pass
    return None


def _fill_and_submit(page: Page, username: str, password: str, appt_url: str) -> bool:
    """Fill the Keycloak username/password form and submit."""
    try:
        # Keycloak login form selectors (standard Keycloak template)
        username_sel = 'input[id="username"], input[name="username"], input[type="email"]'
        password_sel = 'input[id="password"], input[name="password"], input[type="password"]'
        submit_sel   = 'button[type="submit"], input[type="submit"], button[id="kc-login"]'

        # Clear and fill username
        page.wait_for_selector(username_sel, timeout=8000)
        page.fill(username_sel, "")
        page.type(username_sel, username, delay=60)

        # Clear and fill password
        page.fill(password_sel, "")
        page.type(password_sel, password, delay=60)

        # Submit the form
        page.click(submit_sel)

        # Wait for redirect back to TLS (Keycloak will redirect to appt_url)
        try:
            page.wait_for_url("*tlscontact.com*", timeout=15000)
        except Exception:
            pass

        time.sleep(3)

        # Navigate to the appointment page if not already there
        if "tlscontact.com" in page.url and appt_url.split("?")[0] not in page.url:
            try:
                page.goto(appt_url, wait_until="domcontentloaded", timeout=15000)
                time.sleep(2)
            except Exception:
                pass

        if "tlscontact.com" in page.url and "login" not in page.url.lower():
            logger.success(f"Login succeeded — now on: {page.url}")
            return True
        else:
            logger.error(f"Login may have failed — page is: {page.url}")
            return False

    except Exception as e:
        logger.error(f"Form fill failed: {e}")
        return False
