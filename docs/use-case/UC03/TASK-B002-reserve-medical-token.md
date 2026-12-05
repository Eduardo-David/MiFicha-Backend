# Task Spec: TASK-B002 - Implement Remote Medical Token Reservation & Virtual Queue Tracking (CU-03)

- **Task ID:** `B-002`
- **Feature Target:** Remote Token Reservation & Real-Time Virtual Queue Engine
- **Traceability Link:** `CU-03` (in `/docs/use-case/UC03/use-case.md`), `RN-03` (One active token per specialty), `RN-04` (Suspension lock for non-attendance), `task-index.md` (Task B-002)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth & Role Claims), Task `B-001` (Services & Specialties Management)

---

## 1. Context & Objective

The objective of this task is to implement the remote medical token reservation system and real-time virtual queue tracking engine (**CU-03**). 

The system enables authenticated patients to request sequential medical tokens for specific services/specialties while preventing race conditions, enforcing anti-abuse sanctions (**RN-04**), limiting active reservations per specialty (**RN-03**), and broadcasting real-time queue position updates via **WebSockets** to the mobile client application.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Pure Domain Entities: `FichaMedica`, `EstadoFicha`, `SancionPaciente`)
- `src/appointments/domain/ports.py` (Abstract Interfaces: `ITokenRepository`, `IQueueNotifier`)
- `src/appointments/infrastructure/db/models.py` (SQLModel / SQLAlchemy ORM models with concurrency locking)
- `src/appointments/infrastructure/adapters/websocket_notifier.py` (WebSocket Connection Manager & Event Broadcaster)
- `src/appointments/application/reserve_token_use_case.py` (Application Use Case for Token Reservation)
- `src/appointments/infrastructure/api/routes.py` (FastAPI HTTP controller for `/api/v1/appointments/tokens` and WebSocket `/api/v1/appointments/ws/queue/{service_id}`)
- `tests/unit/test_tokens_domain.py` (Unit tests for pure domain rules)
- `tests/integration/test_tokens_api.py` (Integration tests for REST endpoints and concurrency locks)
- `tests/integration/test_tokens_ws.py` (Integration tests for WebSocket real-time queue broadcasts)

### Strictly Forbidden Boundaries:
- **DO NOT** modify pure domain entities in `src/users/domain/` or `src/services/domain/`.
- **DO NOT** attempt to render visual UI or graphics on the backend. The backend provides structured JSON via REST and WebSockets; countdown/visual rendering is strictly client-side.
- **DO NOT** execute un-locked counter generation (`COUNT(*)` without database transaction locking).

---

## 3. Technical Specifications & Business Guardrails

### A. Default Domain Constants
- `DEFAULT_CONSULTATION_MINUTES: int = 15` — Default duration per consultation used to compute estimated service time.

### B. Business Rules & Exceptions Enforcement
1. **Sanction Lock Check (`RN-04` / Exception `E1`):**
   - Query `SancionPaciente` for the authenticated user ID.
   - If an active sanction exists (non-attendance failure within the last 48 hours), deny reservation with `HTTP 403 Forbidden`:
     `{"detail": "Su cuenta tiene una suspensión activa por inasistencia previa. Podrá reservar a partir de [expiration_timestamp]"}`
2. **Single Active Token per Specialty (`RN-03` / Exception `E2`):**
   - Check if the user already holds a token in state `EN_ESPERA` for the target `service_id`.
   - If an active token exists, deny reservation with `HTTP 409 Conflict`:
     `{"detail": "Ya tiene un turno pendiente en esta especialidad. Debe concluirlo o cancelarlo antes de pedir otro"}`
3. **Daily Quota Exhaustion (Exception `E3`):**
   - Check if the total tokens issued for the target doctor/service and date has reached the maximum daily limit.
   - If limit reached, return `HTTP 400 Bad Request`:
     `{"detail": "Cupos agotados para la fecha seleccionada"}`

### C. Atomic Concurrency Control (Race Condition Guardrail)
- Token sequence allocation MUST be transactional using PostgreSQL pessimistic row-locking (`SELECT ... FOR UPDATE`) or atomic DB sequences per `service_id` and `target_date`.
- Sequential token numbers must be gapless, strictly ascending integers (`1, 2, 3...`).

### D. Estimated Service Time Calculation
$$\text{Estimated Time} = \text{Service Start Time} + (\text{Correlative Number} - 1) \times 15\text{ minutes}$$

### E. Real-Time Virtual Queue Engine (WebSockets)
- Define `IQueueNotifier` interface in `src/appointments/domain/ports.py`.
- Implement `WebSocketQueueNotifier` in `src/appointments/infrastructure/adapters/websocket_notifier.py`.
- Upon successful token issuance or status progression, broadcast a WebSocket payload to `/api/v1/appointments/ws/queue/{service_id}`:
  ```json
  {
    "event": "QUEUE_UPDATED",
    "service_id": "uuid-string",
    "current_serving_number": 4,
    "total_tokens_issued": 12,
    "timestamp": "2026-12-05T08:30:00Z"
  }
  ```

---

## 4. API & WebSocket Specification

### A. REST Endpoint: `POST /api/v1/appointments/tokens`
- **Security:** Requires `Bearer Token` (Authenticated Patient).

#### Request Schema: `TokenReservationRequest`
```python
from pydantic import BaseModel
from uuid import UUID
from datetime import date

class TokenReservationRequest(BaseModel):
    service_id: UUID
    doctor_id: UUID
    target_date: date
```

#### Success Response (`201 Created`): `TokenReservationResponse`
```json
{
  "id": "c39a82b1-4f8e-4a1b-9e2c-1d3a5f7b9c1d",
  "token_number": 5,
  "estimated_time": "2026-12-05T09:00:00Z",
  "tokens_ahead": 4,
  "service_name": "Pediatría",
  "status": "EN_ESPERA"
}
```

#### Error Responses:
- `400 Bad Request`: `{"detail": "Cupos agotados para la fecha seleccionada"}` (E3)
- `403 Forbidden`: `{"detail": "Su cuenta tiene una suspensión activa por inasistencia previa..."}` (E1 / RN-04)
- `409 Conflict`: `{"detail": "Ya tiene un turno pendiente en esta especialidad..."}` (E2 / RN-03)

---

### B. REST Endpoint: `GET /api/v1/appointments/queue-status`
- Query Params: `service_id: UUID`, `target_date: date`
- **Response (`200 OK`):**
```json
{
  "service_id": "uuid-string",
  "current_serving_number": 4,
  "total_tokens_issued": 12,
  "tokens_in_line": 8,
  "estimated_wait_minutes": 60
}
```

---

### C. WebSocket Endpoint: `WS /api/v1/appointments/ws/queue/{service_id}`
- Allows mobile and web clients to subscribe to real-time queue position updates.

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Remote Medical Token Reservation & Virtual Queue Tracking (CU-03)

  Scenario: Successful remote token reservation (Happy Path)
    Given an authenticated patient with no active sanctions
    And medical service "Pediatría" has available quotas for today
    When I send a POST request to "/api/v1/appointments/tokens" for "Pediatría"
    Then the response status code should be 201
    And the token status should be "EN_ESPERA"
    And a sequential token number should be assigned
    And a WebSocket event "QUEUE_UPDATED" should be broadcast to "/api/v1/appointments/ws/queue/{service_id}"

  Scenario: Rejection due to active patient sanction (RN-04 / Exception E1)
    Given a patient with a non-attendance sanction registered within the last 48 hours
    When the patient attempts to reserve a token for any service
    Then the response status code should be 403 Forbidden
    And the error detail should specify the suspension expiration time

  Scenario: Rejection due to duplicate active token in same specialty (RN-03 / Exception E2)
    Given a patient holding an active token in "Pediatría" with status "EN_ESPERA"
    When the patient attempts to reserve another token for "Pediatría"
    Then the response status code should be 409 Conflict
    And the reservation must be rejected

  Scenario: Rejection when daily doctor quota is reached (Exception E3)
    Given a medical service with all daily quotas filled
    When a patient attempts to reserve a token
    Then the response status code should be 400 Bad Request
    And the error detail should state "Cupos agotados para la fecha seleccionada"

  Scenario: Concurrency control under simultaneous booking requests
    Given 5 patients simultaneously sending reservation requests for the same service
    When requests are processed concurrently
    Then PostgreSQL pessimistic row-locking prevents duplicate token numbers
    And 5 distinct sequential tokens (e.g., #1, #2, #3, #4, #5) are issued without gaps
```

---

## 6. Quality Gate & Run Protocol

1. Run unit, integration, and WebSocket tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_tokens_domain.py tests/integration/test_tokens_api.py tests/integration/test_tokens_ws.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or concurrency issue during execution.
