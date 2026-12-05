# Task Spec: TASK-B007 - Implement Automatic Attendance Sanction Processor & Push Notification Trigger

- **Task ID:** `B-007`
- **Feature Target:** Automatic Suspension Processor & Sanction Status Endpoint
- **Traceability Link:** `CU-08` (in `Caso de Uso: CU-08 - Aplicar Sanción Automática por Inasistencia`), `RN-04`, `RN-07`
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth), Task `B-002` (Token Reservation & Sanction Check Gate), Task `B-004` (Push Notification Adapter Interface), Task `B-006` (Domain Event `InasistenciaRegistradaEvent`)

---

## 1. Context & Objective

The goal of this task is to implement the asynchronous processing of automatic 48-hour account suspensions whenever a patient incurs an unexcused absence (`NO_ATENDIDO`) in a medical consultation (`CU-08`).

This module follows a strictly **Event-Driven Architecture** (Publish-Subscribe Pattern). It listens to `InasistenciaRegistradaEvent` emitted by Task `B-006` (`CU-07`), records/extends patient sanctions in PostgreSQL, and dispatches push notifications informing users of their suspension status. No public REST endpoint is allowed for manual sanction creation to guarantee pure domain integrity.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Domain entity `SancionPaciente` & validity evaluation methods)
- `src/appointments/domain/ports.py` (Abstract interface `ISanctionRepository`)
- `src/appointments/application/handlers/apply_sanction_handler.py` (Asynchronous event consumer handler)
- `src/appointments/infrastructure/db/models.py` (SQLModel ORM model `SancionPacienteDB` with unique constraints)
- `src/appointments/infrastructure/api/routes.py` (HTTP GET controller for `/sanctions/my-status`)
- `tests/unit/test_sanctions_domain.py` (Unit tests for sanction calculations and additive extensions)
- `tests/integration/test_sanctions_api.py` (Integration tests for event consumption and status endpoint)

### Strictly Forbidden Boundaries:
- **DO NOT** create a public POST/PUT HTTP endpoint to manually trigger or create sanctions. Sanctions MUST strictly originate from `InasistenciaRegistradaEvent`.
- **DO NOT** implement appeal submission forms or endpoints in this task (`POST /sanctions/{id}/appeal` is explicitly **Out of Scope** for `B-007` and deferred to `B-008` / `CU-09`).
- **DO NOT** modify pure domain models under `src/users/` or `src/services/` (read-only imports).

---

## 3. Technical Specifications & Domain Invariants

### A. Additive Sanction Calculation & Idempotency Rules (`RN-04` / `RN-07`)
1. **Event Payload:** `InasistenciaRegistradaEvent(paciente_id: UUID, appointment_id: UUID, timestamp: datetime)`
2. **Idempotency Guardrail:** The ORM table `SancionPacienteDB` MUST enforce a `UNIQUE(appointment_id)` constraint. If an event with an already-processed `appointment_id` is re-delivered, the handler MUST drop it silently without duplicating records or modifying dates.
3. **Additive Extension Rule:**
   - Query if the patient has any existing active sanction (`expires_at > current_event_timestamp`).
   - **If NO active sanction exists:** `start_time = timestamp`, `expires_at = timestamp + timedelta(hours=48)`.
   - **If an active sanction EXISTS:** Calculate additive extension: `new_expires_at = existing_expires_at + timedelta(hours=48)`. Keep `start_time` as the original sanction's start time.

### B. Push Notification Dispatch
Upon successful persistence of the sanction record, the handler invokes `IPushNotificationService.send_push_notification()`:
- **Target Device:** Active push token / `ANDROID_ID` associated with the patient (`Persona`).
- **Notification Payload:**
  - `title`: `"Cuenta Suspendida por Inasistencia"`
  - `body`: `"Se ha registrado inasistencia a su cita. Su cuenta ha sido suspendida por 48 horas (hasta [expires_at]). Podrá enviar una impugnación desde la app."`
  - `sound`: `"alert_sound.mp3"`

### C. Status Query Endpoint
- **`GET /api/v1/appointments/sanctions/my-status`**
  - Requires valid JWT Token (`Bearer`).
  - Evaluates domain method `SancionPaciente.esta_activa(utc_now)`.
  - Returns current suspension status, expiration timestamp, remaining hours, and appeal eligibility flag.

---

## 4. API Specification & Schemas

### Endpoint: `GET /api/v1/appointments/sanctions/my-status`

#### Request Headers:
```http
Authorization: Bearer <JWT_PATIENT_TOKEN>
```

#### Success Response (`200 OK`): `SanctionStatusResponse`
```json
{
  "has_active_sanction": true,
  "sanction_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
  "start_time": "2026-12-05T07:30:00Z",
  "expires_at": "2026-12-07T07:30:00Z",
  "remaining_hours": 47.8,
  "can_appeal": true
}
```

#### Response when no active sanction exists (`200 OK`):
```json
{
  "has_active_sanction": false,
  "sanction_id": null,
  "start_time": null,
  "expires_at": null,
  "remaining_hours": 0.0,
  "can_appeal": false
}
```

#### Client Error Responses:
- `401 Unauthorized`: Invalid or missing JWT token.

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Automatic Attendance Sanction Processing & Status Tracking

  Scenario: Processing an unexcused absence event for a clean account
    Given a patient "patient@mificha.com" with no active sanctions
    When the system consumes an "InasistenciaRegistradaEvent" for appointment "APP-100" at "2026-12-05T08:00:00Z"
    Then a new sanction is created with "expires_at" set to "2026-12-07T08:00:00Z"
    And a push notification is dispatched to the patient's registered device token

  Scenario: Processing a second absence while an active sanction is in effect (Additive Extension)
    Given a patient "patient@mificha.com" with an active sanction expiring at "2026-12-07T08:00:00Z"
    When the system consumes a new "InasistenciaRegistradaEvent" for appointment "APP-101" at "2026-12-06T10:00:00Z"
    Then the active sanction "expires_at" is additively extended to "2026-12-09T08:00:00Z" (48 additional hours)
    And a push notification confirming the extension is dispatched

  Scenario: Idempotent re-delivery of an already processed absence event
    Given a sanction record already exists for appointment "APP-100"
    When the event handler receives a duplicate "InasistenciaRegistradaEvent" for "APP-100"
    Then the duplicate event is ignored
    And no new sanction or date extension is recorded in the database

  Scenario: Checking sanction status via API
    Given an authenticated patient with an active sanction expiring in 24 hours
    When I send a GET request to "/api/v1/appointments/sanctions/my-status"
    Then the response status code should be 200
    And "has_active_sanction" should be true
    And "can_appeal" should be true

  Scenario: Rejection of booking attempt during active sanction (Task B-002 Integration)
    Given a patient with an active sanction expiring at "2026-12-07T08:00:00Z"
    When I send a POST request to "/api/v1/appointments/tokens" to reserve a token
    Then the response status code should be 403 Forbidden
    And the response detail should state "Su cuenta tiene una suspensión activa por inasistencia previa. Podrá reservar a partir de 2026-12-07T08:00:00Z"
```

---

## 6. Quality Gate & Run Protocol

1. Execute unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_sanctions_domain.py tests/integration/test_sanctions_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or syntax error during execution.
