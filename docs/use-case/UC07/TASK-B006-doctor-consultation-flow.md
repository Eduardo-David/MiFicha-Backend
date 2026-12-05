# Task Spec: TASK-B006 - Doctor Live Consultation Flow & Attendance State Transitions

- **Task ID:** `B-006`
- **Feature Target:** Medical Consultation Flow & Attendance State Management
- **Traceability Link:** `CU-07` (in `/docs/use-cases/CU-07.md`), `RN-06` (10-minute strict tolerance), `RN-07` (Inattendance sanction trigger), `task-index.md` (Task B-006)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth & Roles), Task `B-002` (Virtual Queue & WebSockets), Task `B-005` (Doctor Schedules)

---

## 1. Context & Objective

The objective of this task is to implement the real-time consultation workflow for doctors managing patient appointments. The system tracks state transitions for medical tokens (`EN_ESPERA` -> `ATENDIENDO` -> `ATENDIDO` / `NO_ATENDIDO`), enforces a strict 10-minute tolerance rule (`RN-06`) before allowing non-attendance marking, broadcasts queue updates in real-time via WebSockets, and emits domain events (`InasistenciaRegistradaEvent`) for decoupled sanction processing (`RN-07`).

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Domain methods for state transitions: `llamar()`, `finalizar_atencion()`, `marcar_no_atendido()`)
- `src/appointments/domain/events.py` (Domain Event `InasistenciaRegistradaEvent`)
- `src/appointments/domain/exceptions.py` (Exceptions: `ToleranciaNoExpiradaError`, `TransicionEstadoInvalidaError`)
- `src/appointments/application/consultation_flow_use_case.py` (Use Cases for calling next, completing consultation, and marking absence)
- `src/appointments/infrastructure/api/routes.py` (FastAPI HTTP endpoints for doctor consultation management)
- `tests/unit/test_consultation_domain.py` (Unit tests for domain state machine & tolerance rules)
- `tests/integration/test_consultation_api.py` (Integration & WebSocket broadcast tests)

### Strictly Forbidden Boundaries:
- **DO NOT** modify core entities in `src/users/domain/` or `src/services/domain/` (read-only imports permitted).
- **DO NOT** process sanction DB writes directly inside this task; sanction handling MUST be decoupled via `InasistenciaRegistradaEvent`.
- **DO NOT** implement frontend/UI timers or graphics in the backend.

---

## 3. Core Technical Specifications & Domain Rules

### A. State Machine & Transitory Rules
- Appointment Token Statuses (`EstadoFicha`): `EN_ESPERA` -> `ATENDIENDO` -> `ATENDIDO` or `NO_ATENDIDO`.
- State transitions MUST be strictly sequential. Direct transitions from `EN_ESPERA` to `ATENDIDO` without passing through `ATENDIENDO` are forbidden and must raise `TransicionEstadoInvalidaError` (HTTP 409 Conflict).

### B. Calling Next Patient (`POST /api/v1/appointments/tokens/{id}/call`)
- Only a verified doctor (`role == 'doctor'`) assigned to the specific medical service/doctor schedule can call the token.
- Sets `estado = ATENDIENDO`, `called_at = current_timestamp`, and `tolerance_expires_at = current_timestamp + 10_minutes`.
- Broadcasts `QUEUE_UPDATED` event over WebSocket `/api/v1/appointments/ws/queue/{service_id}`.

### C. Completing Consultation (`POST /api/v1/appointments/tokens/{id}/complete`)
- Updates `estado = ATENDIDO` and sets `completed_at = current_timestamp`.
- Broadcasts `QUEUE_UPDATED` event over WebSocket to recalculate remaining waiting times for subsequent patients.

### D. Marking Absence & 10-Minute Tolerance Rule (`RN-06` & `RN-07`)
- **Strict 10-Minute Rule (`RN-06`):** When calling `POST /api/v1/appointments/tokens/{id}/absent`, the domain entity MUST verify `current_timestamp >= tolerance_expires_at`.
- If `current_timestamp < tolerance_expires_at`, the domain raises `ToleranciaNoExpiradaError`. The API MUST return `HTTP 400 Bad Request` with:
  `{"detail": "No han transcurrido los 10 minutos de tolerancia reglamentarios para marcar inasistencia"}`
- When `current_timestamp >= tolerance_expires_at`:
  1. Sets `estado = NO_ATENDIDO`.
  2. Emits `InasistenciaRegistradaEvent(patient_id, token_id, timestamp)`.
  3. Broadcasts `QUEUE_UPDATED` event over WebSocket.

---

## 4. API Specification & Schemas

### Endpoints

#### 1. Call Next Token: `POST /api/v1/appointments/tokens/{token_id}/call`
- **Headers:** `Authorization: Bearer <DOCTOR_JWT>`
- **Response `200 OK` (`ConsultationStatusResponse`):**
```json
{
  "token_id": "uuid-string",
  "status": "ATENDIENDO",
  "called_at": "2026-12-05T08:00:00Z",
  "tolerance_expires_at": "2026-12-05T08:10:00Z"
}
```

#### 2. Complete Consultation: `POST /api/v1/appointments/tokens/{token_id}/complete`
- **Headers:** `Authorization: Bearer <DOCTOR_JWT>`
- **Response `200 OK`:**
```json
{
  "token_id": "uuid-string",
  "status": "ATENDIDO",
  "completed_at": "2026-12-05T08:15:00Z"
}
```

#### 3. Mark Non-Attendance: `POST /api/v1/appointments/tokens/{token_id}/absent`
- **Headers:** `Authorization: Bearer <DOCTOR_JWT>`
- **Response `200 OK`:**
```json
{
  "token_id": "uuid-string",
  "status": "NO_ATENDIDO",
  "event_emitted": "InasistenciaRegistradaEvent"
}
```
- **Error Responses:**
  - `HTTP 400 Bad Request`: `{"detail": "No han transcurrido los 10 minutos de tolerancia reglamentarios para marcar inasistencia"}`
  - `HTTP 403 Forbidden`: `{"detail": "No tiene autorización para gestionar esta consulta"}`
  - `HTTP 409 Conflict`: `{"detail": "Transición de estado no permitida para la ficha"}`

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Doctor Live Consultation Flow and Attendance State Transitions

  Scenario: Doctor calls patient and starts consultation
    Given a patient token in status "EN_ESPERA" for doctor's active schedule
    When the doctor sends a POST request to "/api/v1/appointments/tokens/{token_id}/call"
    Then the token status changes to "ATENDIENDO"
    And "called_at" is set to current timestamp
    And "tolerance_expires_at" is set to current timestamp + 10 minutes
    And a WebSocket broadcast "QUEUE_UPDATED" is emitted

  Scenario: Doctor completes consultation successfully
    Given a patient token in status "ATENDIENDO"
    When the doctor sends a POST request to "/api/v1/appointments/tokens/{token_id}/complete"
    Then the token status changes to "ATENDIDO"
    And a WebSocket broadcast "QUEUE_UPDATED" is emitted

  Scenario: Attempting to mark absent before 10-minute tolerance expires (Tolerance Gate)
    Given a patient token in status "ATENDIENDO" called 5 minutes ago
    When the doctor sends a POST request to "/api/v1/appointments/tokens/{token_id}/absent"
    Then the response status code should be 400
    And the error detail should be "No han transcurrido los 10 minutos de tolerancia reglamentarios para marcar inasistencia"
    And the token status remains "ATENDIENDO"

  Scenario: Marking absent after 10-minute tolerance expires (RN-06 & RN-07)
    Given a patient token in status "ATENDIENDO" called 11 minutes ago
    When the doctor sends a POST request to "/api/v1/appointments/tokens/{token_id}/absent"
    Then the response status code should be 200
    And the token status changes to "NO_ATENDIDO"
    And a domain event "InasistenciaRegistradaEvent" is dispatched
    And a WebSocket broadcast "QUEUE_UPDATED" is emitted
```

---

## 6. Required Developer Environment Reminder

> ⚠️ **Developer Action Required:** Verify that the WebSocket notifier service and Event Dispatcher are configured in your local environment. Run `docker compose exec backend pytest tests/integration/test_consultation_api.py` to ensure real-time queue notifications operate as expected.

---

## 7. Quality Gate & Run Protocol

1. Execute unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_consultation_domain.py tests/integration/test_consultation_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or syntax error during execution.
