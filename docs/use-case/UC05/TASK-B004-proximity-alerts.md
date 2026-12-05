# Task Spec: TASK-B004 - Implement Personalized Proximity Alert Configuration & Push Notification Event Trigger

- **Task ID:** `B-004`
- **Feature Target:** Proximity Alerts & Real-Time Push Notifications (`CU-05`)
- **Traceability Link:** `CU-05` (in `/docs/use-case/UC05/`), `task-index.md` (Task B-004)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth & Device Registration), Task `B-002` (Medical Token Reservation & Real-Time Queue Infrastructure)

---

## 1. Context & Objective

The goal of this task is to implement the personalized proximity alert feature for medical tokens (`CU-05`). Patients holding an active medical token in status `EN_ESPERA` can configure an alert threshold (2, 3, or 5 tokens ahead) to receive an audible push notification on their registered mobile device when their turn is approaching.

The implementation must strictly follow Hexagonal Architecture, Domain-Driven Design (DDD), and the Observer/Publish-Subscribe pattern, separating pure domain evaluation from push notification delivery infrastructure.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Add `umbral_alerta: Optional[int]` and `alerta_enviada: bool` to `FichaMedica`; add domain methods `configurar_alerta()` and `evaluar_disparo_alerta()`)
- `src/appointments/domain/ports.py` (Define abstract interface `IPushNotificationService`)
- `src/appointments/application/configure_alert_use_case.py` (Application use case to configure proximity threshold)
- `src/appointments/application/handlers/check_alerts_handler.py` (Event handler listening to queue position updates)
- `src/appointments/infrastructure/adapters/push_notifier.py` (Infrastructure adapter implementing `IPushNotificationService`)
- `src/appointments/infrastructure/api/routes.py` (FastAPI HTTP controller for `PUT /api/v1/appointments/tokens/{token_id}/alert`)
- `tests/unit/test_alerts_domain.py` (Unit tests for alert domain logic and threshold evaluation)
- `tests/integration/test_alerts_api.py` (Integration tests for alert configuration, immediate dispatch, and push notification triggers)

### Strictly Forbidden Boundaries:
- **DO NOT** modify pure domain models or entities in `src/users/domain/` or `src/services/domain/` (read-only references).
- **DO NOT** hardcode third-party push notification SDKs (e.g., Firebase Cloud Messaging, APNs) directly within application use cases or domain models.
- **DO NOT** allow invalid threshold values outside `{2, 3, 5}`.

---

## 3. Core Technical Specifications & Domain Rules

### A. Domain Entities & Validation Rules (`src/appointments/domain/models.py`)
- **Allowed Threshold Values:** `umbral_alerta` MUST strictly belong to the set `{2, 3, 5}`.
- **Immediate Dispatch Rule:** If a patient configures an alert (e.g., 5 tokens ahead) but the current queue position is already less than or equal to the threshold (e.g., only 2 tokens ahead), the domain MUST immediately trigger the push notification, mark `alerta_enviada = True`, and return `alert_status = "DISPATCHED_IMMEDIATELY"`.
- **Idempotency Guardrail:** The attribute `alerta_enviada: bool` defaults to `False`. A push notification MUST be sent **exactly once**. Once `alerta_enviada == True`, subsequent queue shifts for that token MUST NOT trigger duplicate push notifications.
- **Active Token Precondition:** Proximity alerts can ONLY be configured for tokens in status `EN_ESPERA`. Attempting to set an alert for a canceled (`CANCELADA_POR_USUARIO`) or completed (`ATENDIDA`) token MUST raise `FichaInactivaError`.

### B. Push Notification Port & Adapter (`IPushNotificationService`)
- Abstract interface in `src/appointments/domain/ports.py`:
  ```python
  from abc import ABC, abstractmethod

  class IPushNotificationService(ABC):
      @abstractmethod
      async def send_proximity_alert(self, device_token: str, token_number: int, tokens_remaining: int) -> bool:
          """Sends an audible push notification to the patient's active registered device."""
          pass
  ```
- Implementation in `src/appointments/infrastructure/adapters/push_notifier.py`: `MockPushNotificationService` (captures sent notifications for Pytest assertions in isolation).

### C. Event-Driven Alert Evaluator (`CheckProximityAlertsHandler`)
- Upon receiving a `QUEUE_UPDATED` event (triggered by token reservation `B-002`, token cancellation `B-003`, or doctor call), the handler queries active tokens for the service where `alerta_enviada == False` and `umbral_alerta IS NOT NULL`.
- For each token where `current_position <= token.umbral_alerta`, the handler dispatches the push notification to the patient's registered active device (`ANDROID_ID` / Push Token from `A-005`) and sets `alerta_enviada = True` in PostgreSQL within an atomic transaction.

---

## 4. API Specification & Schemas

### Endpoint: `PUT /api/v1/appointments/tokens/{token_id}/alert`

#### Request Headers:
- `Authorization: Bearer <JWT_PATIENT_TOKEN>`

#### Request Schema: `SetProximityAlertRequest`
```python
from pydantic import BaseModel, Field

class SetProximityAlertRequest(BaseModel):
    threshold_tokens: int = Field(..., description="Alert threshold in tokens ahead. Must be 2, 3, or 5.")
```

#### Success Response (`200 OK`): `SetProximityAlertResponse`
```json
{
  "message": "Proximity alert configured successfully.",
  "token_id": "c39a8f12-8492-4f11-9a71-123456789abc",
  "threshold_tokens": 3,
  "alert_status": "CONFIGURED",
  "current_position": 6
}
```
*Note:* If the alert triggers immediately, `"alert_status"` returns `"DISPATCHED_IMMEDIATELY"`.

#### Client Error Responses:
- `HTTP 400 Bad Request`: `{"detail": "La ficha no se encuentra activa para configurar alertas"}`
- `HTTP 403 Forbidden`: `{"detail": "No tiene autorización para modificar esta ficha"}`
- `HTTP 422 Unprocessable Entity`: `{"detail": "El umbral de alerta debe ser de 2, 3 o 5 turnos previos"}`

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Proximity Alert Configuration & Real-Time Push Dispatch

  Scenario: Successfully configuring a proximity alert when position > threshold
    Given a patient with an active token #8 in status "EN_ESPERA" (current position: 6 ahead)
    When the patient sends a PUT request to "/api/v1/appointments/tokens/{token_id}/alert" with threshold 3
    Then the response status code should be 200
    And the alert_status should be "CONFIGURED"
    And alerta_enviada should be false in the database

  Scenario: Immediate dispatch when threshold is already reached at configuration time
    Given a patient with an active token #4 in status "EN_ESPERA" (current position: 2 ahead)
    When the patient sends a PUT request to "/api/v1/appointments/tokens/{token_id}/alert" with threshold 5
    Then the response status code should be 200
    And the alert_status should be "DISPATCHED_IMMEDIATELY"
    And a push notification should be delivered to the patient's active registered device token
    And alerta_enviada should be true in the database

  Scenario: Rejection of invalid alert threshold values
    Given a patient with an active token in status "EN_ESPERA"
    When the patient sends a PUT request to "/api/v1/appointments/tokens/{token_id}/alert" with threshold 10
    Then the response status code should be 422
    And the response detail should state "El umbral de alerta debe ser de 2, 3 o 5 turnos previos"

  Scenario: Asynchronous push dispatch on queue position advance (Observer Pattern)
    Given a patient with an active token #6 has configured a threshold of 3 tokens ahead (alerta_enviada: false)
    When preceding patients cancel or complete their turn, advancing the queue to position 3 ahead
    Then the CheckProximityAlertsHandler triggers automatically
    And a push notification is sent to the patient's active device
    And alerta_enviada is updated to true
    And subsequent queue shifts do NOT send duplicate notifications (Idempotency)
```

---

## 6. Quality Gate & Run Protocol

1. Run unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_alerts_domain.py tests/integration/test_alerts_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or syntax error during execution.
