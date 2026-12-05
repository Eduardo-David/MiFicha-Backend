"""Push notification and device lookup adapters for Medical Appointments."""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlmodel import Session, select

from src.features.appointments.domain.ports import (
    IDeviceLookupPort,
    IPushNotificationService,
)
from src.features.users.data.models import Device as DbDevice


class MockPushNotificationService(IPushNotificationService):
    """In-memory push notification adapter for deterministic testing."""

    def __init__(self, should_succeed: bool = True) -> None:
        self.should_succeed = should_succeed
        self.sent_alerts: List[Dict[str, Any]] = []
        self.sent_notifications: List[Dict[str, Any]] = []

    async def send_proximity_alert(
        self,
        device_token: str,
        token_number: int,
        tokens_remaining: int,
    ) -> bool:
        if not self.should_succeed:
            return False
        self.sent_alerts.append(
            {
                "device_token": device_token,
                "token_number": token_number,
                "tokens_remaining": tokens_remaining,
                "sound": "alert_sound.mp3",
            }
        )
        return True

    async def send_push_notification(
        self,
        device_token: str,
        title: str,
        body: str,
        sound: str = "alert_sound.mp3",
    ) -> bool:
        if not self.should_succeed:
            return False
        self.sent_notifications.append(
            {
                "device_token": device_token,
                "title": title,
                "body": body,
                "sound": sound,
            }
        )
        return True


class SqlAlchemyDeviceLookup(IDeviceLookupPort):
    """Resolve patient's registered Android hardware identifier from users Device table."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_device_token(self, paciente_id: uuid.UUID) -> Optional[str]:
        device = self.session.exec(
            select(DbDevice).where(DbDevice.user_id == paciente_id)
        ).first()
        return device.android_id if device is not None else None
