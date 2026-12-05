# Task Spec: TASK-B005 - Implement Doctor Availability, Schedule Ranges & Slot Quota Management (CU-06)

- **Task ID:** `B-005`
- **Feature Target:** Doctor Schedule Configuration & Daily Quota Management (CU-06)
- **Traceability Link:** `CU-06` (in `/docs/requirements.md`), `task-index.md` (Task B-005)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-004` (JWT Auth & RBAC), Task `B-001` (Services & Specialties), Task `B-002` (15-min Token Standard)

---

## 1. Context & Objective

The goal of this task is to implement the doctor schedule configuration domain and API endpoints, allowing doctors and hospital administrators to set recurring weekly availability schedules (days of the week, start/end time ranges, and maximum token quotas).

The system must strictly prevent overlapping time ranges, enforce mathematical slot capacity invariants based on standard 15-minute consultation blocks, enforce Role-Based Access Control (RBAC), and protect existing patient reservations against retroactive schedule modifications or quota reductions.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/services/domain/models.py` (Add domain models `HorarioAtencion` and `AgendaDoctor`)
- `src/services/domain/exceptions.py` (Add domain exceptions `HorarioTraslapadoError`, `CapacidadExcedidaError`, `AgendaConReservasError`)
- `src/services/domain/ports.py` (Add repository interface `IScheduleRepository`)
- `src/services/application/configure_schedule_use_case.py` (Application Use Case for schedule management)
- `src/services/infrastructure/db/models.py` (SQLModel / PostgreSQL ORM models for doctor schedules)
- `src/services/infrastructure/api/routes.py` (FastAPI controllers for `/doctors/schedules`)
- `tests/unit/test_schedules_domain.py` (Unit tests for schedule domain logic & invariants)
- `tests/integration/test_schedules_api.py` (Integration tests for schedule endpoints)

### Strictly Forbidden Boundaries:
- **DO NOT** modify authentication logic in `src/users/` (Read-only for JWT token role validation).
- **DO NOT** modify appointment token execution logic in `src/appointments/` (Read-only for checking active reservations).
- **DO NOT** remove active patient reservations during schedule updates.

---

## 3. Core Architecture & Domain Rules

### A. Recurring Weekly Schedule Pattern
Schedules are defined as recurring weekly availability blocks associated with a specific medical service (`service_id`) and doctor (`doctor_id`):
- `day_of_week`: Enum `[MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY, SATURDAY, SUNDAY]`.
- `start_time`: Time object (e.g., `08:00`).
- `end_time`: Time object (e.g., `12:00`).
- `max_tokens`: Integer slot quota (e.g., `16`).

### B. Overlap Prevention Rule (`HorarioTraslapadoError`)
The domain method `HorarioAtencion.validar_sin_traslape(nuevo_rango)` must check that no two schedule ranges for the same doctor and day of the week overlap:
- Overlap Condition: `(StartA < EndB) AND (EndA > StartB)`.
- Violation Action: Raise `HorarioTraslapadoError`. FastAPI maps this to `HTTP 409 Conflict` with detail: `"El rango de horario ingresado se traslapa con una agenda existente"`.

### C. Slot Capacity Invariant (`CapacidadExcedidaError`)
Each schedule block must respect the physical duration constraint assuming standard 15-minute consultation slots (`DEFAULT_SLOT_MINUTES = 15`):
- `max_possible_slots = (end_time - start_time)_in_minutes // 15`
- Constraint: `max_tokens <= max_possible_slots`.
- Violation Action: Raise `CapacidadExcedidaError`. FastAPI maps this to `HTTP 422 Unprocessable Entity` with detail: `"El número de cupos excede la capacidad del rango horario configurado"`.

### D. Active Reservation Protection (`AgendaConReservasError`)
If a doctor attempts to modify, shrink, or delete a schedule block for a day where active patient tokens (`EN_ESPERA`) already exist:
- Domain Check: Query `ITokenRepository` for active tokens in the target time block.
- Constraint: If active tokens exist, modifications that reduce capacity or alter time ranges are strictly forbidden.
- Violation Action: Raise `AgendaConReservasError`. FastAPI maps this to `HTTP 400 Bad Request` with detail: `"No es posible modificar o reducir la agenda porque existen fichas reservadas activas en este horario"`.

### E. RBAC & Ownership Security
- Endpoints require `Authorization: Bearer <JWT_TOKEN>`.
- Allowed Roles: `role in ['doctor', 'admin']`.
- Ownership Check: If the caller is a `doctor`, `sub` in JWT must match `doctor_id`. If `admin`, any `doctor_id` may be updated.
- Unauthorized Violation: Returns `HTTP 403 Forbidden` with detail: `"No tiene autorización para modificar la agenda de este médico"`.

---

## 4. API Specification & Schemas

### Endpoint 1: `POST /api/v1/doctors/schedules`
Configures or updates recurring weekly schedules for a doctor.

#### Request Schema: `DoctorScheduleCreateRequest`
```python
from enum import Enum
from datetime import time
from typing import List
from pydantic import BaseModel, Field, UUID4

class DayOfWeekEnum(str, Enum):
    MONDAY = "MONDAY"
    TUESDAY = "TUESDAY"
    WEDNESDAY = "WEDNESDAY"
    THURSDAY = "THURSDAY"
    FRIDAY = "FRIDAY"
    SATURDAY = "SATURDAY"
    SUNDAY = "SUNDAY"

class ScheduleBlockSchema(BaseModel):
    day_of_week: DayOfWeekEnum
    start_time: time
    end_time: time
    max_tokens: int = Field(..., gt=0, le=100)

class DoctorScheduleCreateRequest(BaseModel):
    service_id: UUID4
    doctor_id: UUID4
    schedules: List[ScheduleBlockSchema] = Field(..., min_length=1)
```

#### Success Response (`201 Created`):
```json
{
  "message": "Agenda y horarios de atención configurados exitosamente.",
  "doctor_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "service_id": "c73d9b1a-8e2b-4d43-a123-5f829b7a4e11",
  "active_schedules_count": 2
}
```

### Endpoint 2: `GET /api/v1/doctors/schedules/{doctor_id}`
Retrieves active schedule ranges and available daily quotas for a given doctor.

#### Success Response (`200 OK`):
```json
{
  "doctor_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "service_id": "c73d9b1a-8e2b-4d43-a123-5f829b7a4e11",
  "schedules": [
    {
      "id": "e81d7f42-9912-4211-b11a-0192837465af",
      "day_of_week": "MONDAY",
      "start_time": "08:00:00",
      "end_time": "12:00:00",
      "max_tokens": 16
    }
  ]
}
```

#### Client Error Responses:
- `HTTP 400 Bad Request`: `{"detail": "No es posible modificar o reducir la agenda porque existen fichas reservadas activas en este horario"}`
- `HTTP 403 Forbidden`: `{"detail": "No tiene autorización para modificar la agenda de este médico"}`
- `HTTP 409 Conflict`: `{"detail": "El rango de horario ingresado se traslapa con una agenda existente"}`
- `HTTP 422 Unprocessable Entity`: `{"detail": "El número de cupos excede la capacidad del rango horario configurado"}`

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Doctor Schedule and Quota Management (CU-06)

  Scenario: Doctor configures recurring weekly schedule successfully
    Given an authenticated user with role "doctor" and doctor_id "DOC-001"
    When I send a POST request to "/api/v1/doctors/schedules" with MONDAY schedule "08:00" to "12:00" and max_tokens 16
    Then the response status code should be 201
    And the database should store 1 active weekly schedule for "DOC-001"

  Scenario: Rejection of overlapping schedule blocks on the same day
    Given an existing schedule for doctor "DOC-001" on MONDAY from "08:00" to "12:00"
    When I send a POST request to "/api/v1/doctors/schedules" for MONDAY from "10:00" to "14:00"
    Then the response status code should be 409
    And the response detail should be "El rango de horario ingresado se traslapa con una agenda existente"

  Scenario: Rejection of slot quota exceeding time range capacity
    Given a doctor setting a schedule on TUESDAY from "08:00" to "10:00" (120 minutes = max 8 slots)
    When I send a POST request to "/api/v1/doctors/schedules" with max_tokens set to 20
    Then the response status code should be 422
    And the response detail should be "El número de cupos excede la capacidad del rango horario configurado"

  Scenario: Protection of existing active reservations during schedule modification
    Given an existing schedule on WEDNESDAY from "08:00" to "12:00" with active patient tokens in EN_ESPERA state
    When the doctor attempts to reduce or delete the WEDNESDAY schedule range
    Then the response status code should be 400
    And the response detail should be "No es posible modificar o reducir la agenda porque existen fichas reservadas activas en este horario"

  Scenario: Unauthorized attempt to modify another doctor's schedule
    Given an authenticated user with role "doctor" and doctor_id "DOC-001"
    When I send a POST request to "/api/v1/doctors/schedules" setting schedules for doctor_id "DOC-999"
    Then the response status code should be 403
    And the response detail should be "No tiene autorización para modificar la agenda de este médico"
```

---

## 6. Quality Gate & Run Protocol

1. Run unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_schedules_domain.py tests/integration/test_schedules_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or syntax error during execution.
