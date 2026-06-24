import smtplib
import ssl
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from pathlib import Path
from loguru import logger

SCREENSHOT_DIR = Path("data/screenshots")


def send_alert(config: dict, booking_url: str, reason: str):
    """Send an email alert when appointment slots are detected."""
    screenshot = _latest_screenshot()
    _send(
        config=config,
        subject="ALERTE — Rendez-vous TLS disponible !",
        body_html=_build_alert_body(booking_url, reason, has_screenshot=screenshot is not None),
        attach_latest_screenshot=screenshot is not None,
    )


def send_test_email(config: dict):
    """Send a test email to verify SMTP settings."""
    _send(
        config=config,
        subject="[TEST] TLS Monitor — Configuration email OK",
        body_html=_build_test_body(),
        attach_latest_screenshot=False,
    )
    print("Test email sent. Check your inbox.")


def _send(config: dict, subject: str, body_html: str, attach_latest_screenshot: bool):
    cfg = config["email"]
    sender = cfg["sender_email"]
    recipient = cfg["recipient_email"]
    password = cfg["sender_password"]
    smtp_server = cfg.get("smtp_server", "smtp.gmail.com")
    smtp_port = cfg.get("smtp_port", 587)

    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = f"TLS Monitor <{sender}>"
    msg["To"] = recipient

    alternative = MIMEMultipart("alternative")
    msg.attach(alternative)
    alternative.attach(MIMEText(body_html, "html", "utf-8"))

    if attach_latest_screenshot:
        screenshot = _latest_screenshot()
        if screenshot:
            with open(screenshot, "rb") as f:
                img = MIMEImage(f.read(), name=screenshot.name)
                img.add_header("Content-ID", "<screenshot>")
                img.add_header("Content-Disposition", "inline", filename=screenshot.name)
                msg.attach(img)

    context = ssl.create_default_context()
    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.ehlo()
            server.starttls(context=context)
            server.login(sender, password)
            server.sendmail(sender, recipient, msg.as_string())
        logger.success(f"Email sent to {recipient}")
    except Exception as e:
        logger.error(f"Failed to send email: {e}")
        raise


def _build_alert_body(booking_url: str, reason: str, has_screenshot: bool = False) -> str:
    now = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    screenshot_html = (
        '\n  <img src="cid:screenshot" style="max-width:100%; border:1px solid #ddd; margin-top:16px;"'
        '\n       alt="Capture d\'écran de la page" />'
        if has_screenshot else ""
    )
    return f"""
<html><body style="font-family: Arial, sans-serif; color: #333;">
  <div style="background:#e8f5e9; border-left:6px solid #4CAF50; padding:20px; margin-bottom:20px;">
    <h2 style="color:#2e7d32; margin:0;">Rendez-vous TLS disponible !</h2>
    <p style="margin:8px 0 0;">Détecté le {now}</p>
  </div>

  <p><strong>Réservez maintenant avant que les créneaux disparaissent :</strong></p>

  <p style="margin:20px 0;">
    <a href="{booking_url}"
       style="background:#1976D2; color:white; padding:14px 24px; text-decoration:none;
              border-radius:6px; font-size:16px; font-weight:bold;">
      Réserver mon rendez-vous
    </a>
  </p>

  <p style="color:#888; font-size:12px;">
    URL de réservation : <a href="{booking_url}">{booking_url}</a><br>
    Raison de la détection : {reason}
  </p>{screenshot_html}

  <hr style="margin-top:30px; border:none; border-top:1px solid #eee;">
  <p style="color:#aaa; font-size:11px;">TLS Monitor — surveillance automatique des créneaux</p>
</body></html>
"""


def _build_test_body() -> str:
    return """
<html><body style="font-family: Arial, sans-serif; color: #333;">
  <div style="background:#e3f2fd; border-left:6px solid #1976D2; padding:20px;">
    <h2 style="color:#1565C0; margin:0;">Test email — Configuration OK</h2>
    <p style="margin:8px 0 0;">
      Votre configuration email fonctionne correctement.<br>
      Vous recevrez une alerte à cette adresse dès qu'un créneau sera disponible.
    </p>
  </div>
</body></html>
"""


def _latest_screenshot() -> Path | None:
    screenshots = sorted(SCREENSHOT_DIR.glob("check_*.png"), key=lambda f: f.stat().st_mtime)
    return screenshots[-1] if screenshots else None
