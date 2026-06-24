import time
import random
from datetime import datetime, timedelta
from loguru import logger
import pytz

from ..browser.session import refresh_cookies, seconds_until_expiry, _refresh_via_brave, _refresh_via_keycloak
from ..browser.auto_login import auto_login_tab
from ..monitor.brave_checker import check_via_brave
from ..monitor.api_checker import check_via_api
from ..notify.email_notifier import send_alert
from ..state import load_state, save_state

_JWT_REFRESH_THRESHOLD = 4 * 60      # refresh JWT when < 4 min left (tokens last 30 min)
_CF_REFRESH_INTERVAL = 25 * 60       # Brave CDP keep-alive every 25 min (cf_bm lasts 30 min)


def run_monitor(config: dict):
    tz = pytz.timezone(config["schedule"]["timezone"])
    consecutive_errors = 0
    last_cf_refresh = 0.0

    logger.info("Monitor started — Brave will stay minimized in taskbar. Press Ctrl+C to stop.")
    _log_schedule(config, tz)

    from ..browser.session import _is_debug_port_open
    if not _is_debug_port_open():
        logger.info("Starting Brave (minimized) for background monitoring...")
        _refresh_via_brave(config)
        last_cf_refresh = time.time()
    else:
        logger.info("Brave already running — connecting via CDP")
        last_cf_refresh = time.time()

    while True:
        try:
            ttl = seconds_until_expiry()
            if ttl < _JWT_REFRESH_THRESHOLD:
                logger.info(f"JWT expires in {int(ttl)}s — refreshing via Keycloak (no browser)")
                ok = _refresh_via_keycloak()
                if not ok:
                    logger.warning("Keycloak refresh failed — Brave CDP will refresh on next cycle")

            cf_age = time.time() - last_cf_refresh
            if cf_age > _CF_REFRESH_INTERVAL:
                logger.info(f"CF cookies {int(cf_age/60)}min old — navigating Brave to TLS (stays minimized)")
                _brave_keep_alive(config)
                last_cf_refresh = time.time()

            success, last_cf_refresh = _do_check_cycle(config, tz, last_cf_refresh)
            if success:
                consecutive_errors = 0

            sleep_secs = _compute_sleep(config, tz)
            wake_at = datetime.now(tz) + timedelta(seconds=sleep_secs)
            logger.info(f"Next check at {wake_at.strftime('%H:%M:%S')} ({sleep_secs}s)")
            time.sleep(sleep_secs)

        except KeyboardInterrupt:
            logger.info("Monitor stopped.")
            break
        except Exception as e:
            consecutive_errors += 1
            logger.error(f"Check cycle error #{consecutive_errors}: {e}")
            if consecutive_errors >= 5:
                logger.critical("5 consecutive errors — pausing 10 minutes")
                time.sleep(600)
                consecutive_errors = 0
            else:
                time.sleep(_compute_sleep(config, tz))


def _do_check_cycle(config: dict, tz, last_cf_refresh: float) -> tuple[bool, float]:
    state = load_state()
    now_str = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S %Z")

    is_available, reason = check_via_brave(config)

    if reason == "brave_not_running":
        logger.warning("Brave not running — restarting (minimized)")
        if _refresh_via_brave(config):
            last_cf_refresh = time.time()
            is_available, reason = check_via_brave(config)
        else:
            logger.warning("Could not start Brave — falling back to API check")
            is_available, reason = check_via_api()

    elif reason == "cloudflare_blocked":
        logger.warning("Cloudflare challenged Brave CDP — doing full Brave refresh")
        if _refresh_via_brave(config):
            last_cf_refresh = time.time()
            is_available, reason = check_via_brave(config)
        else:
            logger.warning("Brave CF refresh failed — falling back to API check")
            is_available, reason = check_via_api()

    elif reason == "session_expired":
        logger.warning("Session expired — attempting auto-login")
        if auto_login_tab(config):
            logger.info("Auto-login succeeded — retrying check")
        else:
            logger.warning("Auto-login failed — falling back to cookie refresh")
            refresh_cookies(config)
        is_available, reason = check_via_brave(config)

    if reason in ("no_template", "no_cookies", "rate_limited", "cdp_error"):
        logger.warning(f"Skipping cycle: {reason}")
        return True, last_cf_refresh

    if is_available is None:
        logger.warning(f"[{now_str}] Inconclusive: {reason}")
        return True, last_cf_refresh

    status = "AVAILABLE" if is_available else "no slots"
    logger.info(f"[{now_str}] {status} | {reason}")

    if is_available:
        re_alert_secs = config["schedule"].get("re_alert_interval_minutes", 15) * 60
        last_ts = state.get("last_alert_ts", 0)
        first_alert = not state.get("last_alert_available")
        time_to_re_alert = (time.time() - last_ts) >= re_alert_secs

        if first_alert or time_to_re_alert:
            appointment_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]
            send_alert(config, appointment_url, reason)
            state["last_alert_available"] = True
            state["last_alert_time"] = now_str
            state["last_alert_ts"] = time.time()
            save_state(state)
            if first_alert:
                logger.success("Alert sent!")
            else:
                logger.success(f"Re-alert sent ({int((time.time() - last_ts) / 60)}min since last)")

    elif state.get("last_alert_available"):
        state["last_alert_available"] = False
        save_state(state)
        logger.info("Slots gone — alert reset for next opening")

    return True, last_cf_refresh


def _brave_keep_alive(config: dict):
    """Reload the existing TLS tab to keep Cloudflare session alive (avoids opening new tabs)."""
    from playwright.sync_api import sync_playwright
    from ..browser.session import _is_debug_port_open, CDP_URL
    from ..browser.driver import save_session

    if not _is_debug_port_open():
        _refresh_via_brave(config)
        return

    appt_url = config["tls"].get("appointment_url") or config["tls"]["base_url"]

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(CDP_URL, timeout=8000)
            context = browser.contexts[0]

            tls_page = None
            for pg in context.pages:
                try:
                    if "tlscontact.com" in pg.url:
                        tls_page = pg
                        break
                except Exception:
                    pass

            if tls_page is not None:
                try:
                    tls_page.reload(wait_until="domcontentloaded", timeout=12000)
                    time.sleep(2)
                    save_session(context)
                    logger.debug("Brave keep-alive: existing TLS tab reloaded")
                except Exception as e:
                    logger.warning(f"Brave keep-alive reload failed: {e}")
            else:
                logger.debug("Brave keep-alive: no TLS tab found — skipping reload")

            browser.close()
    except Exception as e:
        logger.warning(f"Brave keep-alive failed: {e}")


def _compute_sleep(config: dict, tz) -> int:
    sched = config["schedule"]
    now = datetime.now(tz)
    hour = now.hour
    jitter = random.randint(0, sched.get("jitter_max", 45))

    for window_str in sched.get("aggressive_windows", []):
        wh, wm = map(int, window_str.split(":"))
        window_dt = now.replace(hour=wh, minute=wm, second=0, microsecond=0)
        delta = abs((now - window_dt).total_seconds())
        if delta <= sched.get("aggressive_duration_minutes", 20) * 60:
            interval = sched.get("aggressive_interval", 60)
            logger.debug(f"Aggressive window active ({int(delta)}s from {window_str})")
            return max(30, interval + jitter)

    if sched.get("business_start", 7) <= hour < sched.get("business_end", 19):
        return sched.get("business_hours_interval", 300) + jitter

    return sched.get("off_hours_interval", 1800) + jitter


def _log_schedule(config: dict, tz):
    sched = config["schedule"]
    bh = sched.get("business_hours_interval", 300)
    oh = sched.get("off_hours_interval", 1800)
    ag = sched.get("aggressive_interval", 60)
    windows = sched.get("aggressive_windows", [])
    re_alert = sched.get("re_alert_interval_minutes", 15)
    ttl = seconds_until_expiry()
    logger.info(f"Schedule: business={bh}s | off-hours={oh}s | aggressive={ag}s near {windows}")
    logger.info(f"Re-alert interval: {re_alert}min | JWT TTL: {int(ttl)}s ({int(ttl/60)}min) | CF keep-alive every {_CF_REFRESH_INTERVAL//60}min")
