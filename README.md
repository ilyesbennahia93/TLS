# TLS Appointment Monitor

Automatically watches the TLS Contact website and sends you an email the moment a Schengen visa appointment slot opens — configured for the Belgium consulate in Tunis.

Slots appear and vanish within minutes. This tool checks 24/7 so you don't have to sit and refresh the page manually.

---

## Requirements

- **Windows 10/11**
- **Python 3.11+** — [python.org](https://www.python.org/downloads/)
- **Brave Browser** — [brave.com](https://brave.com/) (must be installed at the default path)
- A **Gmail account** with an App Password enabled (for sending alerts)

---

## Setup

### 1. Install dependencies

```
pip install -r requirements.txt
playwright install chromium
```

### 2. Create your config file

Copy the example config and fill in your details:

```
copy config.example.yaml config.yaml
```

Open `config.yaml` and fill in:

| Field | What to put |
|---|---|
| `tls_credentials.username` | Your TLS Contact login email |
| `tls_credentials.password` | Your TLS Contact password |
| `email.sender_email` | Your Gmail address |
| `email.sender_password` | Your Gmail **App Password** (see below) |
| `email.recipient_email` | Where to send the alert (can be same as sender) |

Everything else can be left as-is.

#### How to get a Gmail App Password

1. Go to your Google account → **Security**
2. Enable **2-Step Verification** if not already on
3. Search for **App Passwords**
4. Create one (name it anything, e.g. "TLS Monitor")
5. Copy the 16-character password into `config.yaml`

---

## Running

### First time (or after a long break)

```
python main.py login
```

This opens Brave, logs into your TLS account automatically, and saves the session. Takes about 20 seconds. You don't need to click anything.

### Start the monitor

```
python main.py background
```

The monitor runs invisibly in the background. Brave stays minimized in the taskbar. Logs go to `data/monitor.log`.

### Auto-start on every Windows boot (recommended)

```
python main.py startup
```

After this, Brave and the monitor start automatically whenever you log into Windows. You never need to run the commands above again after the initial setup.

To remove auto-start:

```
python main.py startup-off
```

---

## Other commands

```
python main.py monitor      # run monitor in the current terminal (visible output)
python main.py check        # run a single availability check
python main.py test-email   # send a test alert to verify your email config
```

---

## How it works

**The core problem:** TLS Contact uses Cloudflare bot protection that blocks any script trying to access the page directly — even ones that convincingly impersonate a real browser.

**The solution:** Keep a real Brave browser running in the background with the appointment calendar tab open. The monitor connects to Brave silently and reloads that specific tab for each check. Cloudflare sees a legitimate human-established browser session and lets it through.

**Session management:**
- The login token (JWT) expires every 30 minutes — refreshed silently via Keycloak's API, no browser needed
- The Cloudflare session stays alive through the tab reloads themselves
- If the full session expires (~9 hours), the monitor auto-fills your login credentials in the Brave tab and re-authenticates without any user intervention

**When a slot is found:** an email alert is sent immediately so you can go book it.

---

## File structure

```
config.yaml              ← your personal config (gitignored)
config.example.yaml      ← template to copy from
main.py                  ← CLI entry point
requirements.txt         ← Python dependencies

src/
  browser/
    session.py           ← login, token refresh, Keycloak flow
    auto_login.py        ← automatic re-login when session expires
    driver.py            ← Playwright browser helpers
  monitor/
    brave_checker.py     ← reads the calendar via the existing Brave tab
    scheduler.py         ← main monitoring loop and timing logic
    api_checker.py       ← fallback checker (curl-based)
  notify/
    email_notifier.py    ← sends Gmail alert

data/                    ← created automatically, gitignored
  session.json           ← saved browser session cookies
  monitor.log            ← full log history
```

---

## Troubleshooting

**Monitor says `cloudflare_blocked` repeatedly**
Run `python main.py login` again to get a fresh browser session.

**Login fails / wrong page**
Make sure `tls_credentials.username` and `tls_credentials.password` in `config.yaml` match your TLS Contact account exactly.

**No email received when testing**
Run `python main.py test-email` and check the output. The most common issue is the Gmail App Password — make sure you're using an App Password and not your regular Gmail password.

**Brave closes unexpectedly**
The monitor will detect this and restart Brave automatically on the next check cycle.
