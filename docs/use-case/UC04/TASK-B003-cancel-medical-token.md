# Task Spec: TASK-B003 - Implement Voluntary Medical Token Cancellation & Real-Time Queue Recalculation

- **Task ID:** `B-003`
- **Feature Target:** Medical Appointment Cancellation & Real-Time Virtual Queue Sync (CU-04)
- **Traceability Link:** `CU-04` (Use Case 04), `RN-05` (Cancellation threshold), `Excepción E1` (Late cancellation restriction)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth), Task `B-002` (Medical Token Reservation & Virtual Queue WebSocket)

---

## 1. Context & Objective

The goal of this task is to implement the voluntary cancellation flow for medical tokens reserved by patients (`CU-04`). 

Patients may cancel their pending reservation through the mobile app without incurring any penalty (`RN-05`), provided there are at least two (2) patients ahead in the queue (`posicion_actual_cola >= 2`). 

If the patient's turn is next in line (`posicion_actual_cola <= 1`), the system must enforce exception guardrail `E1` and reject the cancellation request to preserve doctor schedule predictability. Upon a valid cancellation, the system must transition the token state to `CANCELADA_POR_USUARIO` and instantly broadcast a real-time `QUEUE_UPDATED` event via WebSockets (`B-002` adapter) so remaining waiting patients receive updated queue metrics.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Domain methods `FichaMedica.cancelar()`, `FichaMedica.es_cancelable()`)
- `src/appointments/domain/exceptions.py` (Business exceptions `CancelacionExtemporaneaError`, `TokenNoEncontradoError`, `TokenNoPerteneceAlUsuarioError`)
- `src/appointments/application/cancel_token_use_case.py` (Application use case orchestrating domain rules, repository updates, and WebSocket notifications)
- `src/appointments/infrastructure/api/routes.py` (HTTP endpoint `POST /api/v1/appointments/tokens/{token_id}/cancel`)
- `tests/unit/test_cancel_domain.py` (Unit tests for domain cancellation rules)
- `tests/integration/test_cancel_api.py` (Integration tests for cancellation API & WebSocket event propagation)

### Strictly Forbidden Boundaries:
- **DO NOT** modify any file under `src/users/` or `src/services/` (read-only references).
- **DO NOT** perform physical deletion of records (`DELETE FROM fichas_medicas`). The cancellation MUST be logical by updating the status field to preserve historical tracking.
- **DO NOT** record any sanction or penalty against the patient when cancellation succeeds under `RN-05`.

---

## 3. Core Architecture & Business Rules

### A. Domain Encapsulation (`src/appointments/domain/models.py`)
- Define state transition rule: Token status must transition from `EN_ESPERA` to `CANCELADA_POR_USUARIO`.
- Implement `es_cancelable(posicion_actual_cola: int) -> bool`:
  - Returns `True` if `posicion_actual_cola >= 2`.
  - Returns `False` if `posicion_actual_cola <= 1`.
- Implement `cancelar(posicion_actual_cola: int) -> None`:
  - If token status is not `EN_ESPERA`, raise `TokenEstadoInvalidoError("La ficha ya se encuentra cancelada o finalizada")`.
  - If `not self.es_cancelable(posicion_actual_cola)`, raise `CancelacionExtemporaneaError("No es posible cancelar cuando su turno es el siguiente. Debe presentarse a la consulta")`.
  - Set `self.estado = EstadoFicha.CANCELADA_POR_USUARIO`.
  - Set `self.updated_at = datetime.now(timezone.utc)`.

### B. Ownership Verification & Security Guardrail
- The Use Case `CancelTokenUseCase` MUST verify that the `paciente_id` contained inside the token matches the `sub` (User UUID) from the authenticated patient's JWT token.
- If the token belongs to another user, raise `TokenNoPerteneceAlUsuarioError("No tiene autorización para cancelar esta ficha")` resulting in `HTTP 403 Forbidden`.

### C. Real-Time Propagation via WebSockets (`IQueueNotifier`)
- Upon successful database commit of the cancellation, `CancelTokenUseCase` MUST call `queue_notifier.notify_queue_updated(service_id=token.service_id)`.
- Reuses the `WebSocketQueueNotifier` adapter built in `B-002` to broadcast the updated queue count to connected WebSocket clients (`WS /api/v1/appointments/ws/queue/{service_id}`).

---

## 4. API Specification & Schemas

### Endpoint: `POST /api/v1/appointments/tokens/{token_id}/cancel`

#### Request Headers:
- `Authorization: Bearer <JWT_PATIENT_TOKEN>`

#### Path Parameters:
- `token_id` (UUID, required): Unique identifier of the reserved medical token.

#### Success Response (`200 OK`): `CancelTokenResponse`
```json
{
  "message": "Reserva cancelada exitosamente. El cupo ha sido liberado.",
  "token_id": "a3b8c9d0-1234-5678-9abc-def012345678",
  "status": "CANCELADA_POR_USUARIO"
}
```

#### Client Error Responses:
- `HTTP 400 Bad Request` (Exception E1):
  ```json
  {
    "detail": "No es posible cancelar cuando su turno es el siguiente. Debe presentarse a la consulta"
  }
  ```
- `HTTP 403 Forbidden` (Ownership Violation):
  ```json
  {
    "detail": "No tiene autorización para cancelar esta ficha"
  }
  ```
- `HTTP 404 Not Found` (Token Missing):
  ```json
  {
    "detail": "Ficha médica no encontrada"
  }
  ```
- `HTTP 409 Conflict` (Invalid State Transition):
  ```json
  {
    "detail": "La ficha ya se encuentra cancelada o finalizada"
  }
  ```

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Voluntary Medical Token Cancellation (CU-04)

  Scenario: Successful token cancellation with sufficient advance notice (RN-05)
    Given an authenticated patient with JWT token for user "patient-123"
    And an active medical token "token-001" in status "EN_ESPERA" for "patient-123"
    And there are 3 patients ahead in the queue (posicion_actual_cola = 3)
    When I send a POST request to "/api/v1/appointments/tokens/token-001/cancel"
    Then the response status code should be 200
    And the token status should be updated to "CANCELADA_POR_USUARIO"
    And no penalty sanction should be registered for "patient-123"
    And a WebSocket broadcast "QUEUE_UPDATED" should be emitted for the service

  Scenario: Rejection of late cancellation when next in line (Exception E1)
    Given an authenticated patient with JWT token for user "patient-123"
    And an active medical token "token-002" in status "EN_ESPERA" for "patient-123"
    And there is only 1 patient ahead in the queue (posicion_actual_cola = 1)
    When I send a POST request to "/api/v1/appointments/tokens/token-002/cancel"
    Then the response status code should be 400
    And the response detail should be "No es posible cancelar cuando su turno es el siguiente. Debe presentarse a la consulta"
    And the token status should remain "EN_ESPERA"

  Scenario: Rejection of cancellation attempt on another patient's token (Security Guardrail)
    Given an authenticated patient with JWT token for user "patient-999"
    And an active medical token "token-001" belonging to user "patient-123"
    When I send a POST request to "/api/v1/appointments/tokens/token-001/cancel"
    Then the response status code should be 403
    And the response detail should be "No tiene autorización para cancelar esta ficha"

  Scenario: Rejection of cancellation on an already completed token
    Given an authenticated patient with JWT token for user "patient-123"
    And a medical token "token-003" in status "ATENDIDO"
    When I send a POST request to "/api/v1/appointments/tokens/token-003/cancel"
    Then the response status code should be 409
    And the response detail should be "La ficha ya se encuentra cancelada o finalizada"
```

---

## 6. Quality Gate & Verification Protocol

1. Run unit and integration tests inside the Docker environment:
   ```bash
   docker compose exec backend pytest tests/unit/test_cancel_domain.py tests/integration/test_cancel_api.py
   ```
2. **Quality Rule:** The AI Agent is allowed a maximum of **THREE (3) attempts** to fix any test failure or syntax error during execution.
