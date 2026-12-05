# Task Spec: TASK-B008 - Implement Attendance Sanction Appeal Submission & Evidence Upload

- **Task ID:** `B-008`
- **Feature Target:** Attendance Sanction Appeals & Proof Evidence Management (CU-09)
- **Traceability Link:** `CU-09` (in Note `Caso de Uso: CU-09`), `RN-08` (Mandatory Documentary Evidence), `task-index.md` (Task B-008)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Authentication), Task `B-007` (Automatic Attendance Sanction Processor)

---

## 1. Context & Objective

The objective of this task is to allow sanctioned patients to submit a formal appeal requesting the revocation or review of an active attendance sanction (`B-007`).

The application must expose a `POST /api/v1/appointments/sanctions/{sanction_id}/appeals` endpoint accepting `multipart/form-data`. The patient must provide a written justification and attach a mandatory documentary evidence file (e.g., medical certificate photo, emergency receipt). The submission creates an `ImpugnacionSancion` record in `PENDIENTE_DE_REVISION` status. The active sanction remains enforced during the review process until an administrator resolves the appeal.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/appointments/domain/models.py` (Add pure domain entity `ImpugnacionSancion` and `EstadoImpugnacion` Enum)
- `src/appointments/domain/ports.py` (Add abstract port `IMediaStorageService`)
- `src/appointments/domain/exceptions.py` (Add `FaltaEvidenciaDocumentalError`, `SancionNoImpugnableError`, `ImpugnacionDuplicadaError`)
- `src/appointments/application/submit_appeal_use_case.py` (Application Use Case for submitting appeals)
- `src/appointments/infrastructure/adapters/media_storage.py` (Adapter implementing `IMediaStorageService` for local/cloud file storage)
- `src/appointments/infrastructure/db/models.py` (SQLModel ORM model `ImpugnacionSancionDB`)
- `src/appointments/infrastructure/api/routes.py` (FastAPI HTTP controller for `POST /sanctions/{sanction_id}/appeals`)
- `tests/unit/test_appeals_domain.py` (Unit tests for appeal domain logic)
- `tests/integration/test_appeals_api.py` (Integration & BDD tests for appeal submission endpoint)

### Strictly Forbidden Boundaries:
- **DO NOT** expose administrator review/approval endpoints in this task (reserved for admin module).
- **DO NOT** modify pure domain rules in `/src/users/` or `/src/services/` (read-only).
- **DO NOT** deactivate or pause the active sanction automatically upon appeal submission (the sanction remains active).

---

## 3. Core Technical Specifications & Domain Rules

### A. Pure Domain Entity (`ImpugnacionSancion`)
- Define `EstadoImpugnacion` Enum: `PENDIENTE_DE_REVISION`, `APROBADA`, `RECHAZADA`.
- Define `ImpugnacionSancion` in `src/appointments/domain/models.py`:
  - `id: UUID`
  - `sancion_id: UUID`
  - `paciente_id: UUID`
  - `motivo: str` (Minimum length: 10 characters)
  - `evidencia_url: str` (Storage URL/path of uploaded image)
  - `estado: EstadoImpugnacion` (Default: `PENDIENTE_DE_REVISION`)
  - `created_at: datetime`

### B. Mandatory Evidence Rule (`RN-08`)
- The domain method `ImpugnacionSancion.crear(...)` MUST validate that `evidencia_url` is provided and non-empty.
- If no file is attached, the system MUST raise `FaltaEvidenciaDocumentalError`, which FastAPI maps to `HTTP 400 Bad Request` with message:
  `{"detail": "Es obligatorio adjuntar una imagen de comprobante o evidencia médica para procesar la impugnación"}`.

### C. Active Sanction Precondition & Single Pending Appeal Constraint
- Before creating an appeal, the use case MUST verify via `SancionPaciente.esta_activa()` that the target sanction is active and belongs to the authenticated patient (`paciente_id == sub_jwt`).
- If the sanction is inactive or non-existent, raise `SancionNoImpugnableError` (`HTTP 400 Bad Request`).
- If an appeal for the specified `sancion_id` is already in `PENDIENTE_DE_REVISION` state, raise `ImpugnacionDuplicadaError` (`HTTP 409 Conflict`).

### D. File Storage Adapter (`IMediaStorageService`)
- Define abstract port `IMediaStorageService` in `src/appointments/domain/ports.py`:
  - `save_file(file_content: bytes, filename: str, content_type: str) -> str`
- Implement `LocalStorageService` adapter in `src/appointments/infrastructure/adapters/media_storage.py` saving files under `/media/appeals/`.

---

## 4. API Specification & Schemas

### Endpoint: `POST /api/v1/appointments/sanctions/{sanction_id}/appeals`

- **Headers:** `Authorization: Bearer <JWT_PATIENT_TOKEN>`
- **Content-Type:** `multipart/form-data`

#### Form Request Parameters:
- `motivo`: `str` (Form field, min 10 chars)
- `file`: `UploadFile` (Form file, must be image/pdf format)

#### Success Response (`201 Created`):
```json
{
  "message": "Su solicitud de impugnación fue enviada exitosamente y será evaluada por el administrador.",
  "appeal_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "sanction_id": "14dfcf22-a78e-4033-a4a0-ebf724a0d217",
  "evidence_url": "/media/appeals/evidence_123.jpg",
  "status": "PENDIENTE_DE_REVISION"
}
```

#### Error Responses:
- `HTTP 400 Bad Request`: `{"detail": "Es obligatorio adjuntar una imagen de comprobante o evidencia médica para procesar la impugnación"}` (Missing file or empty field)
- `HTTP 400 Bad Request`: `{"detail": "No posee una sanción activa en curso para impugnar"}`
- `HTTP 403 Forbidden`: `{"detail": "No tiene autorización para impugnar esta sanción"}`
- `HTTP 409 Conflict`: `{"detail": "Ya existe una solicitud de impugnación pendiente para esta sanción"}`

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Attendance Sanction Appeal Submission & Evidence Upload

  Scenario: Successful appeal submission with valid documentary evidence
    Given a patient with an active attendance sanction "SANC-001"
    When the patient submits a POST request to "/api/v1/appointments/sanctions/SANC-001/appeals" with multipart form containing motivo "Medical emergency certificate" and image file "doctor_note.jpg"
    Then the response status code should be 201
    And the response body status should be "PENDIENTE_DE_REVISION"
    And the evidence file should be stored via IMediaStorageService
    And the sanction status should remain active during administrative review

  Scenario: Rejection of appeal submission without attached evidence file (RN-08 Gate)
    Given a patient with an active attendance sanction "SANC-001"
    When the patient submits a POST request to "/api/v1/appointments/sanctions/SANC-001/appeals" with motivo "I was sick" but without any attached file
    Then the response status code should be 400
    And the response detail should be "Es obligatorio adjuntar una imagen de comprobante o evidencia médica para procesar la impugnación"

  Scenario: Rejection of appeal for inactive or non-existent sanction
    Given a patient with no active sanction
    When the patient submits an appeal request for a non-existent sanction ID
    Then the response status code should be 400
    And the response detail should be "No posee una sanción activa en curso para impugnar"

  Scenario: Prevention of duplicate pending appeals
    Given a patient with an existing appeal in "PENDIENTE_DE_REVISION" for sanction "SANC-001"
    When the patient submits a second appeal for "SANC-001"
    Then the response status code should be 409
    And the response detail should be "Ya existe una solicitud de impugnación pendiente para esta sanción"
```

---

## 6. Quality Gate & Run Protocol

1. Execute unit and integration tests inside Docker container:
   ```bash
   docker compose exec backend pytest tests/unit/test_appeals_domain.py tests/integration/test_appeals_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or boundary violation.
