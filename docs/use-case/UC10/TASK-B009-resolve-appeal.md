# Task Spec: TASK-B009 - Implement Admin Appeal Resolution & Sanction Removal Flow

- **Task ID:** `B-009`
- **Feature Target:** Admin Appeal Resolution & Sanction Clearing (CU-10)
- **Traceability Link:** `CU-10` (in `Caso de Uso: CU-10 - Resolver Impugnación de Sanción`), `task-index.md` (Task B-009)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth with 'admin' role), Task `B-007` (Automatic Sanctions), Task `B-008` (Sanction Appeals)

---

## 1. Context & Objective

The objective of this task is to implement the backend domain logic, transaction management, and API endpoints for hospital administrators to review and resolve patient sanction appeals (`CU-10`). 

When an administrator approves an appeal, the active 48-hour sanction associated with the patient must be deactivated immediately (`expires_at = utc_now`, `is_active = False`) within an atomic database transaction, restoring the patient's ability to book appointments (`B-002`). When an appeal is rejected, a mandatory written rejection reason must be recorded and transmitted via a push notification to the patient.

The UI rendering for the admin web panel is strictly **Out of Scope** for this backend task.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Domain methods `ImpugnacionSancion.resolver()`, state guards)
- `src/appointments/application/resolve_appeal_use_case.py` (Application use cases for listing and resolving appeals)
- `src/appointments/infrastructure/api/routes.py` (Admin FastAPI HTTP endpoints `/api/v1/admin/appeals/...`)
- `tests/unit/test_resolve_appeals_domain.py` (Unit tests for domain state transitions and validation)
- `tests/integration/test_resolve_appeals_api.py` (Integration tests for admin resolution endpoints)

### Strictly Forbidden Boundaries:
- **DO NOT** modify pure domain models in `/src/users/` or `/src/services/` (read-only).
- **DO NOT** physically delete sanction records from PostgreSQL (`DELETE FROM sanctions`). Sanctions must be deactivated logically (`expires_at = utc_now`).
- **DO NOT** implement frontend HTML/CSS/JS components or Web UI templates.

---

## 3. Technical Specifications & Business Rules

### A. Domain State Machine & Atomic Transaction
- `ImpugnacionSancion` State Transition: `PENDIENTE_DE_REVISION` -> `APROBADA` | `RECHAZADA`.
- **State Machine Guard:** Attempting to call `.resolver()` on an appeal that is not in `PENDIENTE_DE_REVISION` state MUST raise `AppealAlreadyResolvedError` (`HTTP 409 Conflict`).
- **Approval Rule (`APPROVED`):**
  1. Set `impugnacion.estado = EstadoImpugnacion.APROBADA`.
  2. Set `sancion.expires_at = utc_now` and `sancion.is_active = False` inside the same PostgreSQL transaction.
  3. Dispatch push notification via `IPushNotificationService`: `"Su impugnación ha sido aprobada. Su cuenta ha sido reactivada exitosamente"`.
- **Rejection Rule (`REJECTED`):**
  1. Require `rejection_reason` (string, min 10 chars). If missing or empty, raise `RejectionReasonRequiredError` (`HTTP 400 Bad Request`).
  2. Set `impugnacion.estado = EstadoImpugnacion.RECHAZADA` and record `impugnacion.motivo_rechazo`.
  3. Sanction remains active until its original 48-hour expiration.
  4. Dispatch push notification via `IPushNotificationService` containing the exact `rejection_reason` written by the administrator.

---

## 4. API Endpoints Specification

### 1. `GET /api/v1/admin/appeals/pending`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Response `200 OK`:** List of pending appeals with patient ID, sanction ID, reason, evidence URL, and creation timestamp.

### 2. `POST /api/v1/admin/appeals/{appeal_id}/resolve`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Request Body:**
  ```json
  {
    "decision": "APPROVED",
    "rejection_reason": null
  }
  ```
  *(For `REJECTED`, `rejection_reason` is mandatory)*.
- **Success Response (`200 OK`):**
  ```json
  {
    "message": "La impugnación ha sido resuelta exitosamente.",
    "appeal_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "status": "APPROVED",
    "sanction_cleared": true
  }
  ```
- **Error Responses:**
  - `400 Bad Request`: `{"detail": "Se requiere especificar un motivo explícito para rechazar la impugnación"}`
  - `403 Forbidden`: `{"detail": "No tiene privilegios de Administrador para resolver esta solicitud"}`
  - `409 Conflict`: `{"detail": "La solicitud de impugnación ya ha sido resuelta previamente"}`

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Admin Appeal Resolution & Sanction Clearing

  Scenario: Admin approves a valid appeal (Happy Path)
    Given a pending appeal for an active 48-hour sanction
    When an admin sends a POST request to "/api/v1/admin/appeals/{appeal_id}/resolve" with decision "APPROVED"
    Then the appeal status changes to "APROBADA"
    And the associated sanction is marked inactive immediately (expires_at = utc_now)
    And a push notification is sent notifying the patient of account reactivation
    And the response status code should be 200

  Scenario: Admin rejects an appeal with a written reason (Alternative Path A1)
    Given a pending appeal for an active sanction
    When an admin sends a POST request to "/api/v1/admin/appeals/{appeal_id}/resolve" with decision "REJECTED" and reason "El certificado médico no coincide con la fecha de la cita"
    Then the appeal status changes to "RECHAZADA"
    And the rejection reason is persisted
    And the sanction remains active until original expiration
    And a push notification containing the rejection reason is sent to the patient
    And the response status code should be 200

  Scenario: Rejection attempt without a written reason (Validation Gate)
    Given a pending appeal
    When an admin sends a POST request with decision "REJECTED" and null or short reason
    Then the response status code should be 400
    And the response detail should be "Se requiere especificar un motivo explícito para rechazar la impugnación"

  Scenario: Attempting to resolve an already resolved appeal (State Machine Guard)
    Given an appeal already in "APROBADA" or "RECHAZADA" status
    When an admin attempts to resolve it again
    Then the response status code should be 409
    And the response detail should be "La solicitud de impugnación ya ha sido resuelta previamente"

  Scenario: Non-admin user attempts resolution (RBAC Protection)
    Given a authenticated user with role "patient"
    When the user sends a POST request to "/api/v1/admin/appeals/{appeal_id}/resolve"
    Then the response status code should be 403
```

---

## 6. Quality Gate Protocol

1. Run unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_resolve_appeals_domain.py tests/integration/test_resolve_appeals_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve test failures.
