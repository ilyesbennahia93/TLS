"""
TLS Contact Appointment Monitor
--------------------------------
Commands:
  python main.py login        -- Open browser for manual login (one-time setup)
  python main.py monitor      -- Start monitoring loop (Brave minimized for CF refresh)
  python main.py background   -- Launch monitor as invisible background process
  python main.py stop         -- Stop a running background monitor
  python main.py startup      -- Install Windows auto-start (Brave + monitor on login)
  python main.py startup-off  -- Remove Windows auto-start tasks
  python main.py test-email   -- Send a test email to verify SMTP config
  python main.py check        -- Run a single availability check
"""

import os
import sys
import subprocess
from pathlib import Path
import yaml
from loguru import logger

LOG_FILE = Path("data/monitor.log")
PID_FILE = Path("data/monitor.pid")


def _setup_logging():
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(
        sys.stderr,
        level="INFO",
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}",
    )
    logger.add(str(LOG_FILE), level="DEBUG", rotation="5 MB", retention="7 days", encoding="utf-8")


def load_config() -> dict:
    config_path = Path("config.yaml")
    if not config_path.exists():
        logger.error("config.yaml not found -- run from the project root directory")
        sys.exit(1)
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _acquire_lock():
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text().strip())
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True,
            )
            if str(pid) in result.stdout:
                print(f"Monitor is already running (PID {pid}).")
                print(f"Stop it first:  python main.py stop")
                sys.exit(1)
        except Exception:
            pass
    PID_FILE.write_text(str(os.getpid()))


def _release_lock():
    try:
        PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def main():
    _setup_logging()
    config = load_config()
    command = sys.argv[1] if len(sys.argv) > 1 else "monitor"

    if command == "login":
        from src.browser.session import login_interactive
        login_interactive(config)

    elif command == "monitor":
        from src.browser.driver import session_exists
        from src.browser.session import login_interactive

        if not session_exists():
            logger.warning("No session found -- running login first")
            login_interactive(config)
            config = load_config()

        if not config["tls"].get("appointment_url"):
            logger.error("appointment_url not set -- run 'python main.py login' first")
            sys.exit(1)

        _acquire_lock()
        try:
            from src.monitor.scheduler import run_monitor
            run_monitor(config)
        finally:
            _release_lock()

    elif command == "background":
        project_dir = Path(__file__).parent.resolve()
        pythonw = Path(sys.executable).parent / "pythonw.exe"
        if not pythonw.exists():
            pythonw = Path(sys.executable)

        log_path = project_dir / "data" / "monitor.log"
        stdout_log = project_dir / "data" / "bg_stdout.txt"
        stderr_log = project_dir / "data" / "bg_stderr.txt"

        # Snapshot the current PID before spawning so we can detect a genuinely new one
        import time as _time
        old_pid = None
        if PID_FILE.exists():
            try:
                old_pid = int(PID_FILE.read_text().strip())
            except Exception:
                pass

        print(f"Starting monitor in background...")
        print(f"Logs: {log_path}")
        print(f"To stop: python main.py stop")
        print()

        ps_cmd = (
            f"Start-Process -FilePath '{pythonw}' "
            f"-ArgumentList 'main.py monitor' "
            f"-WorkingDirectory '{project_dir}' "
            f"-RedirectStandardOutput '{stdout_log}' "
            f"-RedirectStandardError '{stderr_log}' "
            f"-WindowStyle Hidden"
        )
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            print("Failed to start background process:")
            print(result.stderr[:300])
            sys.exit(1)

        # Poll monitor.pid for up to 3s to confirm the child actually acquired the lock
        for _ in range(6):
            _time.sleep(0.5)
            if PID_FILE.exists():
                try:
                    new_pid = int(PID_FILE.read_text().strip())
                    if new_pid != old_pid:
                        print(f"Monitor started (PID {new_pid}).")
                        print("Brave will stay minimized in the taskbar.")
                        print(f"Logs: {log_path}")
                        break
                except Exception:
                    pass
        else:
            print("Could not start monitor — already running or crashed on startup.")
            print(f"Check {stdout_log} for details.")

    elif command == "stop":
        if PID_FILE.exists():
            try:
                pid = int(PID_FILE.read_text().strip())
                result = subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True, text=True,
                )
                if result.returncode == 0:
                    print(f"Monitor (PID {pid}) stopped.")
                else:
                    print("Monitor was not running — cleaned up stale PID file.")
                PID_FILE.unlink(missing_ok=True)
            except Exception as e:
                print(f"Failed: {e}")
        else:
            print("No running monitor found (no PID file).")

    elif command == "startup":
        _install_startup(config)

    elif command == "startup-off":
        _remove_startup()

    elif command == "check":
        from src.browser.session import _is_debug_port_open

        if _is_debug_port_open():
            from src.monitor.brave_checker import check_via_brave
            is_available, reason = check_via_brave(config)
        else:
            from src.monitor.api_checker import check_via_api
            from src.browser.interceptor import template_exists
            if not template_exists():
                print("No API template -- run 'python main.py login' first.")
                sys.exit(1)
            is_available, reason = check_via_api()

        status = "AVAILABLE" if is_available else ("INCONCLUSIVE" if is_available is None else "NO SLOTS")
        print(f"\nResult : {status}\nReason : {reason}\n")

    elif command == "test-email":
        _check_email_config(config)
        from src.notify.email_notifier import send_test_email
        send_test_email(config)

    else:
        print(__doc__)
        sys.exit(1)


def _install_startup(config: dict):
    """
    Install auto-start via the Windows user Startup folder — no admin required.
    Creates two VBScript launchers: one for Brave (with debug port), one for the monitor.
    """
    project_dir = Path(__file__).parent.resolve()
    pythonw = Path(sys.executable).parent / "pythonw.exe"
    if not pythonw.exists():
        pythonw = Path(sys.executable)

    brave_candidates = [
        Path(r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
        Path(r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe"),
    ]
    brave_exe = next((p for p in brave_candidates if p.exists()), None)
    if brave_exe is None:
        print("ERROR: Could not find Brave browser.")
        sys.exit(1)

    from src.browser.session import BRAVE_PROFILE

    startup_dir = Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"

    brave_vbs = startup_dir / "TLSMonitor_Brave.vbs"
    brave_vbs.write_text(
        'Set ws = CreateObject("WScript.Shell")\n'
        'Dim cmd\n'
        f'cmd = Chr(34) & "{brave_exe}" & Chr(34)'
        f' & " --remote-debugging-port=9222"'
        f' & " --user-data-dir=" & Chr(34) & "{BRAVE_PROFILE}" & Chr(34)'
        f' & " --no-first-run --no-default-browser-check"'
        f' & " --disable-blink-features=AutomationControlled"'
        f' & " --exclude-switches=enable-automation"'
        f' & " --disable-infobars"\n'
        'ws.Run cmd, 2, False\n',
        encoding="utf-8"
    )

    # Poll the Brave debug port (up to ~65s) instead of a fixed 30s sleep.
    # This avoids a race where the monitor starts before Brave is ready.
    monitor_vbs = startup_dir / "TLSMonitor_Python.vbs"
    monitor_vbs.write_text(
        'WScript.Sleep 5000\n'
        'Dim oHTTP, bReady, i\n'
        'Set oHTTP = CreateObject("MSXML2.XMLHTTP")\n'
        'bReady = False\n'
        'For i = 1 To 30\n'
        '    On Error Resume Next\n'
        '    oHTTP.Open "GET", "http://localhost:9222/json", False\n'
        '    oHTTP.Send\n'
        '    If Err.Number = 0 Then\n'
        '        If oHTTP.Status = 200 Then\n'
        '            bReady = True\n'
        '            Exit For\n'
        '        End If\n'
        '    End If\n'
        '    Err.Clear\n'
        '    On Error GoTo 0\n'
        '    WScript.Sleep 2000\n'
        'Next\n'
        'If bReady Then\n'
        '    Set ws = CreateObject("WScript.Shell")\n'
        f'    ws.CurrentDirectory = "{project_dir}"\n'
        f'    ws.Run Chr(34) & "{pythonw}" & Chr(34) & " main.py monitor", 0, False\n'
        'End If\n',
        encoding="utf-8"
    )

    print("Auto-start installed! No admin required.")
    print()
    print("Every time you log into Windows:")
    print("  1. Brave starts minimized (with debug port)")
    print("  2. Monitor starts once Brave is ready (polls debug port, up to 65s)")
    print()
    print("Files created in your Startup folder:")
    print(f"  {brave_vbs}")
    print(f"  {monitor_vbs}")
    print()
    print("IMPORTANT: You still need to do ONE manual login the very first time,")
    print("or after a very long absence (session expired on disk):")
    print("  python main.py login")
    print()
    print("After that, the auto-login in config.yaml handles re-authentication automatically.")
    print()
    print("To remove auto-start:  python main.py startup-off")


def _remove_startup():
    """Remove the VBScript auto-start files from the Windows Startup folder."""
    startup_dir = Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    removed = []
    for name in ("TLSMonitor_Brave.vbs", "TLSMonitor_Python.vbs"):
        p = startup_dir / name
        if p.exists():
            p.unlink()
            removed.append(name)
    if removed:
        print(f"Removed: {', '.join(removed)}")
        print("Monitor will no longer auto-start on login.")
    else:
        print("No auto-start files found.")


def _check_email_config(config: dict):
    cfg = config.get("email", {})
    missing = [
        k for k in ("sender_email", "sender_password", "recipient_email")
        if not cfg.get(k) or "YOUR_" in str(cfg.get(k, ""))
    ]
    if missing:
        logger.error(f"Fill these email fields in config.yaml first: {missing}")
        sys.exit(1)


if __name__ == "__main__":
    main()
