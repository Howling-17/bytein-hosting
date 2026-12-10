import os
import smtplib
from email.message import EmailMessage


def send_portal_email(recipient: str, subject: str, text_body: str) -> None:
    host = os.getenv("BYTEIN_SMTP_HOST", "").strip()
    if not host:
        raise RuntimeError("El envío de correo no está configurado.")
    try:
        port = int(os.getenv("BYTEIN_SMTP_PORT", "1025"))
    except ValueError as error:
        raise RuntimeError("BYTEIN_SMTP_PORT debe ser un número.") from error

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.getenv("BYTEIN_SMTP_FROM", "no-reply@bytein.local")
    message["To"] = recipient
    message.set_content(text_body)

    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if os.getenv("BYTEIN_SMTP_STARTTLS", "false").lower() == "true":
            smtp.starttls()
        username = os.getenv("BYTEIN_SMTP_USERNAME", "")
        password = os.getenv("BYTEIN_SMTP_PASSWORD", "")
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
