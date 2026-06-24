import base64
import json
import time
import subprocess
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from loguru import logger
from .driver import save_session, SESSION_FILE

CONFIG_FILE = Path("config.yaml")

BRAVE_EXE = r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"
BRAVE_PROFILE = str(Path.home() / "AppData" / "Local" / "BraveSoftware" / "Brave-Browser" / "User Data")
DEBUG_PORT = 9222
CDP_URL = f"http://localhost:{DEBUG_PORT}"

_KC_AUTH = "https://auth.visas-be.tlscontact.com/auth/realms/atlas/protocol/openid-connect/auth"
_KC_DOMAINS = {"auth.visas-be.tlscontact.com"}
_TLS_DOMAINS = {"tlscontact.com", "visas-be.tlscontact.com", "auth.visas-be.tlscontact.com"}


# ── Public API ───────────────────────────────────────────────────────────────

def login_interactive(config: dict):
    creds = config.get("tls_credentials", {})
    username = creds.get("username", "").strip()
    password = creds.get("password", "").strip()
    has_creds = bool(username and password)

    print("\n" + "=" * 62)
    print("  TLS MONITOR - SESSION SETUP")
    print("=" * 62)
    print()
    print("  Starting Brave...")

    _restart_brave(minimized=False)
    time.sleep(5)

    if has_creds:
        print("  Credentials found — logging in automatically, please wait...")
        _auto_login_and_navigate(username, password, config)
    else:
        print("  No credentials in config.yaml — manual login required.")
        print()
        print("  Steps:")
        print(f"  1. Go to: {config['tls']['base_url']}")
        print("  2. Log in")
        print("  3. Navigate to the appointment calendar")
        print("  4. Wait ~5 seconds, then press Enter here")
        print()
        input("  Press Enter AFTER you reach the calendar screen...")
        _capture_session(config)


def _auto_login_and_navigate(username: str, password: str, config: dict):
    """Fully automated login: fills credentials, navigates to calendar, captures session."""
    from playwright.sync_api import sync_playwright

    appt_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]
    base_url = config["tls"]["base_url"]

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=10000)
        except Exception as e:
            print(f"\n  ERROR: Could not connect to Brave ({e})")
            return

        try:
            context = browser.contexts[0]
            pages = context.pages
            page = pages[0] if pages else context.new_page()

            # Navigate to TLS — will redirect to Keycloak login (not Cloudflare-protected)
            print("  Navigating to TLS login page...")
            try:
                page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass
            time.sleep(3)

            # If redirected to Keycloak login, fill in credentials
            if any(kw in page.url.lower() for kw in ("login", "auth", "keycloak")):
                print("  Filling in credentials...")
                try:
                    username_sel = 'input[id="username"], input[name="username"], input[type="email"]'
                    password_sel = 'input[id="password"], input[name="password"], input[type="password"]'
                    submit_sel   = 'button[type="submit"], input[type="submit"], button[id="kc-login"]'

                    page.wait_for_selector(username_sel, timeout=8000)
                    page.fill(username_sel, "")
                    page.type(username_sel, username, delay=60)
                    page.fill(password_sel, "")
                    page.type(password_sel, password, delay=60)
                    page.click(submit_sel)

                    # Wait for Keycloak to redirect back to TLS
                    try:
                        page.wait_for_url("*tlscontact.com*", timeout=15000)
                    except Exception:
                        pass
                    time.sleep(3)
                    print("  Login submitted — waiting for redirect...")
                except Exception as e:
                    print(f"  WARNING: Auto-fill failed ({e}) — you may need to log in manually in the Brave window.")
                    input("  Press Enter after you've logged in...")

            # Navigate to the appointment calendar
            print(f"  Navigating to appointment calendar...")
            from .interceptor import APIInterceptor
            interceptor = APIInterceptor()
            interceptor.attach(page)
            try:
                page.goto(appt_url, wait_until="domcontentloaded", timeout=20000)
            except Exception:
                pass

            # Wait for Cloudflare challenge to resolve (up to 12s)
            deadline = time.time() + 12
            time.sleep(3)
            while time.time() < deadline:
                snippet = page.content()[:2000].lower()
                if "just a moment" not in snippet and "__cf_chl" not in page.url:
                    break
                time.sleep(1.5)

            final_url = page.url
            print(f"  Reached: {final_url}")

            save_session(context)
            _update_appointment_url(final_url, config)
            interceptor.save_best()

            print("\n  Session saved!")
            browser.close()

        except Exception as e:
            print(f"  ERROR during auto-login: {e}")
            browser.close()
            return

    print("  Done. Brave is open with the calendar loaded.")
    print("  You can minimize Brave — the monitor will keep it alive.")
    print("  Run: python main.py background\n")


def refresh_cookies(config: dict) -> bool:
    """
    Refresh auth tokens. Tries Keycloak implicit flow first (no browser).
    Falls back to Brave CDP if the Keycloak session has expired.
    """
    logger.info("Refreshing auth tokens...")

    if _refresh_via_keycloak():
        return True

    logger.warning("Keycloak implicit refresh failed — falling back to Brave CDP")
    return _refresh_via_brave(config)


def seconds_until_expiry() -> float:
    """Decode tls_auth JWT and return seconds until expiry. Returns 0 if expired/unreadable."""
    try:
        raw = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        tls_auth = next((c["value"] for c in raw if c["name"] == "tls_auth"), None)
        if not tls_auth:
            return 0.0
        payload_b64 = tls_auth.split(".")[1]
        payload_b64 += "=" * (4 - len(payload_b64) % 4)
        payload = json.loads(base64.b64decode(payload_b64))
        return max(0.0, payload.get("exp", 0) - time.time())
    except Exception:
        return 0.0


def is_session_valid(config: dict) -> bool:
    return SESSION_FILE.exists() and SESSION_FILE.stat().st_size > 10


# ── Keycloak implicit flow (browser-free) ────────────────────────────────────

def _refresh_via_keycloak() -> bool:
    """
    Use Keycloak implicit flow (prompt=none) to get fresh tokens without any browser.
    Requires KEYCLOAK_SESSION cookie to still be valid.
    """
    try:
        kc_cookies = _load_cookies_for_domains(_KC_DOMAINS)
        if not kc_cookies.get("KEYCLOAK_SESSION"):
            logger.debug("No KEYCLOAK_SESSION cookie — can't do Keycloak refresh")
            return False

        cookie_header = "; ".join(f"{k}={v}" for k, v in kc_cookies.items())
        params = urllib.parse.urlencode({
            "client_id": "tlscitizen",
            "response_type": "token id_token",
            "scope": "openid",
            "redirect_uri": "https://visas-be.tlscontact.com/",
            "prompt": "none",
            "response_mode": "fragment",
            "nonce": f"monitor_{int(time.time())}",
        })

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def http_error_302(self, req, fp, code, msg, headers):
                raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)
            http_error_301 = http_error_302

        opener = urllib.request.build_opener(_NoRedirect)
        req = urllib.request.Request(
            f"{_KC_AUTH}?{params}",
            headers={
                "Cookie": cookie_header,
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/125.0.0.0",
            },
        )

        try:
            with opener.open(req, timeout=10) as _:
                pass
            return False  # should always redirect
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location", "")
            if "#" not in loc:
                error_hint = loc[:120] if loc else "no location header"
                logger.debug(f"Keycloak redirect missing fragment: {error_hint}")
                return False

            fragment = loc.split("#", 1)[1]
            fqs = urllib.parse.parse_qs(fragment)

            if "error" in fqs:
                err = fqs["error"][0]
                desc = fqs.get("error_description", [""])[0]
                logger.debug(f"Keycloak implicit error: {err} — {desc}")
                return False

            access_token = fqs.get("access_token", [""])[0]
            id_token = fqs.get("id_token", [""])[0]
            if not access_token:
                return False

            _apply_new_tokens(access_token, id_token)

            # Decode and log expiry
            try:
                p = access_token.split(".")[1]
                p += "=" * (4 - len(p) % 4)
                exp = json.loads(base64.b64decode(p)).get("exp", 0)
                ttl = int(exp - time.time())
                logger.success(f"Keycloak refresh OK — new token valid for {ttl}s ({ttl//60}min)")
            except Exception:
                logger.success("Keycloak refresh OK")

            return True

    except Exception as e:
        logger.warning(f"Keycloak refresh exception: {e}")
        return False


def _apply_new_tokens(access_token: str, id_token: str):
    """Write the new tls_auth / tls_id values into session.json."""
    if not SESSION_FILE.exists():
        return
    cookies = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    updated_auth = updated_id = False
    for c in cookies:
        if c["name"] == "tls_auth" and access_token:
            c["value"] = access_token
            updated_auth = True
        elif c["name"] == "tls_id" and id_token:
            c["value"] = id_token
            updated_id = True
    if not updated_auth and access_token:
        cookies.append({
            "name": "tls_auth", "value": access_token,
            "domain": ".tlscontact.com", "path": "/",
            "httpOnly": False, "secure": True, "sameSite": "None",
        })
    if not updated_id and id_token:
        cookies.append({
            "name": "tls_id", "value": id_token,
            "domain": ".tlscontact.com", "path": "/",
            "httpOnly": False, "secure": True, "sameSite": "None",
        })
    SESSION_FILE.write_text(json.dumps(cookies, indent=2), encoding="utf-8")


# ── Brave CDP fallback ───────────────────────────────────────────────────────

def _refresh_via_brave(config: dict) -> bool:
    """Reconnect to Brave via CDP, navigate TLS to trigger Keycloak refresh, save cookies."""
    from playwright.sync_api import sync_playwright

    if not _is_debug_port_open():
        logger.info("Debug port not open — restarting Brave (minimized)")
        _restart_brave(minimized=True)
        time.sleep(5)

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=10000)
            context = browser.contexts[0]

            # Reuse any existing TLS tab to avoid opening suspicious new tabs.
            appt_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]
            existing = next(
                (pg for pg in context.pages if "tlscontact.com" in pg.url), None
            )
            page = existing or context.new_page()

            try:
                page.goto(appt_url, wait_until="commit", timeout=12000)
            except Exception:
                pass
            time.sleep(4)  # let Keycloak refresh tokens in background
            save_session(context)
            browser.close()

        logger.success("Brave CDP refresh OK — appointment tab ready")
        return True
    except Exception as e:
        logger.error(f"Brave CDP refresh failed: {e}")
        return False


def _load_cookies_for_domains(domains: set) -> dict:
    if not SESSION_FILE.exists():
        return {}
    try:
        raw = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        return {c["name"]: c["value"] for c in raw
                if any(d in c.get("domain", "") for d in domains)}
    except Exception:
        return {}


# ── Brave helpers ────────────────────────────────────────────────────────────

def _restart_brave(minimized: bool = True):
    """Kill any existing Brave, restart with debug port. If minimized=True, start as taskbar icon."""
    subprocess.run(["taskkill", "/F", "/IM", "brave.exe"], capture_output=True)
    time.sleep(2)

    args = [
        BRAVE_EXE,
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={BRAVE_PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",  # hides navigator.webdriver
        "--exclude-switches=enable-automation",
        "--disable-infobars",
    ]
    if minimized:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 2  # SW_SHOWMINIMIZED — stays in taskbar, no window in foreground
        subprocess.Popen(args, startupinfo=si)
    else:
        subprocess.Popen(args)


def _is_debug_port_open() -> bool:
    try:
        urllib.request.urlopen(f"http://localhost:{DEBUG_PORT}/json", timeout=2)
        return True
    except Exception:
        return False


def _capture_session(config: dict):
    from playwright.sync_api import sync_playwright

    print("\n  Connecting to Brave and capturing session...")
    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=10000)
        except Exception as e:
            print(f"\n  ERROR: Could not connect to Brave ({e})")
            print("  Make sure Brave opened successfully and try again.")
            return

        try:
            context = browser.contexts[0]
            pages = context.pages
            current_page = pages[-1] if pages else context.new_page()
            current_url = current_page.url

            # Reload while interceptor is attached to capture the slot-check XHR template
            from .interceptor import APIInterceptor
            interceptor = APIInterceptor()
            interceptor.attach(current_page)
            try:
                current_page.reload(wait_until="domcontentloaded", timeout=15000)
                time.sleep(3)
            except Exception:
                pass

            save_session(context)
            _update_appointment_url(current_url, config)
            interceptor.save_best()

            print(f"\n  Session saved. Appointment URL: {current_url}\n")
        finally:
            browser.close()


def _update_appointment_url(url: str, config: dict):
    if not url or url == "about:blank" or "tlscontact.com" not in url:
        return
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        lines = f.read().splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("appointment_url:"):
            lines[i] = f'  appointment_url: "{url}"'
            break
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
