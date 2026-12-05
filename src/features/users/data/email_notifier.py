"""Email notification adapters implementing IEmailService."""

from __future__ import annotations

import logging
from typing import Dict, List

from src.features.users.domain.ports import IEmailService

logger = logging.getLogger(__name__)


class MockEmailService(IEmailService):
    """Deterministic email service adapter for development and testing.

    Never stores or logs plaintext passwords to standard output or log streams.
    """

    def __init__(self, should_succeed: bool = True) -> None:
        self.should_succeed = should_succeed
        self.sent_recipients: List[Dict[str, str]] = []

    def send_credentials_email(
        self,
        email: str,
        temp_password: str,
        user_name: str,
    ) -> bool:
        """Simulate credential email delivery with configurable failure mode."""
        if not self.should_succeed:
            logger.warning("Simulated email dispatch failure for recipient %s", email)
            return False

        self.sent_recipients.append(
            {
                "email": email,
                "user_name": user_name,
                "password_length": str(len(temp_password)),
            }
        )
        return True
