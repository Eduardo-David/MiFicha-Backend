"""SMTP email service implementation for sending credential emails.

Usa smtplib del estándar de Python para enviar correos electrónicos
a través de un servidor SMTP (Gmail, Outlook, SendGrid, etc.).

Importante: NUNCA almacena ni registra contraseñas en logs estándar.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from src.features.users.domain.ports import IEmailService

logger = logging.getLogger(__name__)


class SmtpEmailService(IEmailService):
    """Envia credenciales temporales mediante un servidor SMTP."""

    def __init__(
        self,
        smtp_host: str,
        smtp_port: int,
        smtp_user: str,
        smtp_password: str,
        use_tls: bool = True,
    ) -> None:
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.smtp_user = smtp_user
        self.smtp_password = smtp_password
        self.use_tls = use_tls

    def send_credentials_email(
        self,
        email: str,
        temp_password: str,
        user_name: str,
    ) -> bool:
        """Envía las credenciales por SMTP y retorna True si fue exitoso."""
        try:
            from email.mime.text import MIMEText

            msg = MIMEText(
                f"Hola {user_name},\n\n"
                f"Tus credenciales temporales para MiFicha son:\n\n"
                f"Correo: {email}\n"
                f"Contraseña temporal: {temp_password}\n\n"
                f"Por favor cambia tu contraseña al primer inicio de sesión.\n"
                f"\n"
                f"Saludos,\n"
                f"Equipo MiFicha"
            )
            msg["Subject"] = "Credenciales de acceso - MiFicha"
            msg["From"] = self.smtp_user
            msg["To"] = email

            import smtplib

            with smtplib.SMTP(self.smtp_host, self.smtp_port) as server:
                if self.use_tls:
                    server.starttls()
                server.login(self.smtp_user, self.smtp_password)
                server.send_message(msg)

            logger.info("Credenciales enviadas exitosamente a %s", email)
            return True

        except Exception as e:
            logger.error(
                "Error enviando credenciales a %s: %s", email, str(e),
                exc_info=True,
            )
            return False