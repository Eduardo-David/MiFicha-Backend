
# Task Spec: TASK-B001 - Implement Medical Services and Specialties Management

- **Task ID:** `B-001`
- **Feature Target:** Medical Services & Specialties Catalog Management (CU-02)
- **Traceability Link:** `CU-02` (in `SEGUNDA_ESPECIFICACION.md`), `RN-02`, `task-index.md` (Module B)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-002` (Database Schemas), Task `A-004` (JWT Authentication Flow)

---

## 1. Context & Objective

The goal of this task is to implement full lifecycle management for **Medical Services and Specialties (`ServicioMedico`)** as defined in Use Case `CU-02`. This module enables hospital administrators to create, update, activate, and inactivate medical specialties/services (e.g., Pediatrics, Cardiology, Dentistry) via a web management portal.

Changes to medical services must immediately synchronize with the mobile application catalog (`GET /api/v1/services?active_only=true`). Inactivating a service (`is_active = False`) MUST strictly preserve all historical patient records, appointment logs, and past tokens associated with that service without performing physical deletion in PostgreSQL (Rule **RN-02**).

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/services/__init__.py`
- `src/services/domain/models.py` (Pure Domain Entity: `ServicioMedico`)
- `src/services/domain/ports.py` (Abstract Interface: `IServiceRepository`)
- `src/services/domain/exceptions.py` (Domain Exceptions: `DuplicateServiceError`, `ServiceNotFoundError`)
- `src/services/infrastructure/db/models.py` (SQLModel DB Model `ServicioMedicoDB`)
- `src/services/infrastructure/db/repository.py` (Adapter implementing `IServiceRepository`)
- `src/services/application/services_use_cases.py` (Use cases: `CreateServiceUseCase`, `ListServicesUseCase`, `UpdateServiceStatusUseCase`)
- `src/services/infrastructure/api/routes.py` (FastAPI router for `/api/v1/services`)
- `tests/unit/test_services_domain.py` (Unit tests for pure domain logic)
- `tests/integration/test_services_api.py` (Integration tests for API endpoints)

### Strictly Forbidden Boundaries:
- **DO NOT** modify existing user authentication or domain models in `src/users/`.
- **DO NOT** modify Alembic migration files manually.
- **DO NOT** execute physical hard deletions (`DELETE FROM ...`) on medical services when inactivating them. The inactivation must be logical (`is_active = False`) to maintain historical integrity (RN-02).

---

## 3. Business Rules & Domain Logic Specs

### A. Pure Domain Entity (`src/services/domain/models.py`)
Implement the `ServicioMedico` entity as a pure Python class (no Pydantic/SQLAlchemy/FastAPI imports):

```python
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
import uuid

@dataclass
class ServicioMedico:
    id: str
    nombre: str
    descripcion: str
    requisitos: str
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def inactivar(self) -> None:
        """Sets is_active to False. Preserves historical records (RN-02)."""
        self.is_active = False

    def activar(self) -> None:
        """Sets is_active to True."""
        self.is_active = True
```

### B. Business Rule Validations & Exceptions
1. **Duplicate Service Name (Exception E1):** Service names must be unique (case-insensitive). Attempting to create or rename a service with an existing name must raise `DuplicateServiceError`.
2. **Historical Preservation (RN-02):** Inactivating a service marks `is_active = False`. Past records remain untouched in the database.

---

## 4. API Specification & Schemas

### Endpoints Overview

#### 1. `GET /api/v1/services`
- **Query Parameter:** `active_only: bool = False` (If `True`, filters services where `is_active == True`).
- **Access:** Authenticated users (App Mobile & Admin Web).
- **Response `200 OK`:** List of `ServiceResponse`.

#### 2. `POST /api/v1/services`
- **Access:** Authenticated users with role `'admin'` only.
- **Request Body (`CreateServiceRequest`):**
  ```python
  from pydantic import BaseModel, Field

  class CreateServiceRequest(BaseModel):
      nombre: str = Field(..., min_length=3, max_length=100)
      descripcion: str = Field(..., min_length=5, max_length=500)
      requisitos: str = Field(..., min_length=3, max_length=500)
  ```
- **Response `201 Created`:** `ServiceResponse`.
- **Errors:** 
  - `401 Unauthorized`: Token missing or invalid.
  - `403 Forbidden`: User role is not `'admin'`.
  - `409 Conflict`: `{"detail": "El servicio ya se encuentra registrado"}` (Exception E1).

#### 3. `PATCH /api/v1/services/{service_id}/status`
- **Access:** Authenticated users with role `'admin'` only.
- **Request Body (`UpdateServiceStatusRequest`):**
  ```python
  class UpdateServiceStatusRequest(BaseModel):
      is_active: bool
  ```
- **Response `200 OK`:** `ServiceResponse`.
- **Errors:**
  - `404 Not Found`: `{"detail": "Servicio medico no encontrado"}`.
  - `403 Forbidden`: Non-admin user.

---

## 5. BDD Acceptance Criteria (Gherkin Scenarios)

```gherkin
Feature: CU-02 Manage Medical Services and Specialties

  Scenario: Admin successfully creates a new medical service
    Given an authenticated user with role "admin"
    When I send a POST request to "/api/v1/services" with name "Pediatría", description "Atención médica infantil", and requirements "Carnet de vacunación"
    Then the response status code should be 201
    And the response body should contain "id" and "is_active" equal to true

  Scenario: Rejection of duplicate service name (Exception E1)
    Given an existing service named "Pediatría"
    When an admin sends a POST request to "/api/v1/services" with name "pediatría"
    Then the response status code should be 409
    And the detail message should be "El servicio ya se encuentra registrado"

  Scenario: Admin inactivates a medical service (Alternative A1 & RN-02)
    Given an existing active service "Odontología" with ID "serv-123"
    When an admin sends a PATCH request to "/api/v1/services/serv-123/status" with is_active false
    Then the response status code should be 200
    And the service status should become inactive
    And past records and appointment history associated with "Odontología" remain untouched in PostgreSQL

  Scenario: Non-admin user attempts admin service creation (Role Authorization Guardrail)
    Given an authenticated user with role "patient"
    When the user sends a POST request to "/api/v1/services"
    Then the response status code should be 403
    And the response detail should indicate insufficient privileges

  Scenario: Mobile app queries active services catalog
    Given 2 active services ("Pediatría", "Cardiología") and 1 inactive service ("Dermatología")
    When a mobile client sends a GET request to "/api/v1/services?active_only=true"
    Then the response status code should be 200
    And the list should contain 2 services ("Pediatría" and "Cardiología")
```

---

## 6. Required Developer Environment Reminder

> ⚠️ **Developer Action Required:** Ensure `DATABASE_URL` and `JWT_SECRET_KEY` are properly configured in your local `.env` environment before running unit/integration tests.

---

## 7. Quality Gate & Run Protocol

1. Execute test suite inside the Docker container:
   ```bash
   docker compose exec backend pytest tests/unit/test_services_domain.py tests/integration/test_services_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve any test failure or syntax error during execution.
