# Task Spec: TASK-B010 - Implement Staff User Account Management & Temporary Credential Email Dispatch

- **Task ID:** `B-010`
- **Feature Target:** Staff User Account Management (CU-11)
- **Traceability Link:** `CU-11` (in `Caso de Uso: CU-11 - Gestionar Cuentas de Usuarios (Doctores y Admins)`), `task-index.md` (Task B-010)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-002` (Database Schemas), Task `A-004` (JWT Auth & Bcrypt Hashing), Task `B-001` (Services & Specialties)

---

## 1. Context & Objective

The objective of this task is to implement the backend domain logic, ports/adapters, and administrative API endpoints for hospital administrators (`role == 'admin'`) to manage staff accounts (`doctor` and `admin` roles) (`CU-11`).

Administrators must be able to register new staff accounts, assign a mandatory medical specialty to doctors (`B-001`), emit secure temporary credentials via email, list existing staff accounts, and logically activate/inactivate accounts.

Upon registration, the system generates a secure 12-character temporary password, enforces a mandatory password change on first login (`must_change_password = True`), hashes the password using Bcrypt (`A-004`), and dispatches an email via an abstract `IEmailService` port. If email dispatch fails, the account creation in PostgreSQL is preserved with an email status marked for later retry (`email_status = 'PENDING_RETRY'`), guaranteeing that database transactions are not rolled back due to external mail delivery failures.

Web UI form rendering and frontend layout components are strictly **Out of Scope** for this backend task.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/users/domain/models.py` (Domain entities `UsuarioPersonal`, `RolPersonal`, domain invariant `must_change_password`, specialty validation)
- `src/users/domain/ports/email_service.py` (Abstract port interface `IEmailService`)
- `src/users/application/manage_staff_use_cases.py` (Use cases for staff creation, listing, status toggle, and email dispatch)
- `src/users/infrastructure/adapters/email_notifier.py` (Adapter implementing `IEmailService` with fallback failure handling)
- `src/users/infrastructure/api/routes.py` (FastAPI HTTP endpoints under `/api/v1/admin/users`)
- `tests/unit/test_staff_domain.py` (Unit tests for staff domain logic, specialty invariants, and password rules)
- `tests/integration/test_staff_api.py` (Integration tests for staff registration, duplicate email rejection, status toggling, and email failure fallback)

### Strictly Forbidden Boundaries:
- **DO NOT** modify appointment domain models or routes in `/src/appointments/` (read-only).
- **DO NOT** physically delete staff user accounts from PostgreSQL (`DELETE FROM accounts`). Account inactivation must be logical (`is_active = False`).
- **DO NOT** implement frontend HTML/CSS/JS components or Web UI templates.

---

## 3. Technical Specifications & Business Rules

### A. Staff Registration & Specialty Invariant
- **Role Assignment:** Supported staff roles are `doctor` and `admin`.
- **Doctor Specialty Invariant:** If `role == 'doctor'`, the request MUST contain a valid `especialidad_id` corresponding to an active medical service (`B-001`). If `especialidad_id` is missing or invalid, raise `EspecialidadRequeridaError` (`HTTP 422 Unprocessable Entity`).
- **Admin Role Invariant:** If `role == 'admin'`, `especialidad_id` MUST be `None`.
- **Duplicate Email Guard:** If the provided email address is already registered in `CuentaDB`, raise `CorreoDuplicadoError` (`HTTP 409 Conflict`).

### B. Temporary Credentials & Mandatory First-Login Password Change
- **Password Generation:** Generate a cryptographically secure 12-character temporary password containing uppercase, lowercase, numbers, and special characters.
- **Mandatory Change Flag:** Newly created staff accounts MUST have `must_change_password = True`. When logging in via `/api/v1/auth/login` (`A-004`), accounts with `must_change_password = True` must be flagged in the response payload or require password update before executing operational actions.
- **Bcrypt Hashing:** Hash the temporary password using `BcryptPasswordHasher` (`A-004`) before persisting to PostgreSQL.

### C. Email Dispatch & Non-Blocking Failure Handling
- **Email Port Interface (`IEmailService`):** Defines `send_credentials_email(email: str, temp_password: str, user_name: str) -> bool`.
- **Failure Resilience Rule:** Account creation in PostgreSQL and credential email dispatch MUST be decoupled from transactional rollback:
  - Create and commit account record in PostgreSQL.
  - Attempt email dispatch via `IEmailService`.
  - If email dispatch succeeds: Set `email_status = 'SENT'`.
  - If email dispatch fails: Set `email_status = 'PENDING_RETRY'` and log the failure. The account remains created in the database, allowing administrators to trigger a manual email resend via `POST /api/v1/admin/users/{user_id}/resend-email`.

### D. Logical Account Status Management
- `PATCH /api/v1/admin/users/{user_id}/status`: Allows toggling `is_active` (`True` / `False`).
- Setting `is_active = False` disables authentication for the staff member immediately without deleting past historical logs or appointment records.

---

## 4. API Endpoints Specification

### 1. `POST /api/v1/admin/users`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Request Body (`StaffCreateRequest`):**
  ```json
  {
    "full_name": "Dr. Carlos Mendoza",
    "email": "carlos.mendoza@mificha.com",
    "role": "doctor",
    "especialidad_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6"
  }
  ```
- **Success Response (`201 Created`):**
  ```json
  {
    "message": "Cuenta de personal creada exitosamente.",
    "user_id": "8f9a2b1c-3d4e-5f6a-7b8c-9d0e1f2a3b4c",
    "email": "carlos.mendoza@mificha.com",
    "role": "doctor",
    "especialidad_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "must_change_password": true,
    "email_status": "SENT"
  }
  ```
- **Error Responses:**
  - `409 Conflict`: `{"detail": "El correo electrónico ya se encuentra registrado"}`
  - `422 Unprocessable Entity`: `{"detail": "Es obligatorio asignar una especialidad médica válida para la cuenta de Doctor"}`
  - `403 Forbidden`: `{"detail": "No tiene privilegios de Administrador para gestionar personal"}`

### 2. `GET /api/v1/admin/users`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Query Params:** `?role=doctor&is_active=true` (Optional filters).
- **Response `200 OK`:** List of staff users with name, email, role, specialty, active status, and email dispatch status.

### 3. `PATCH /api/v1/admin/users/{user_id}/status`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Request Body:**
  ```json
  {
    "is_active": false
  }
  ```
- **Success Response (`200 OK`):**
  ```json
  {
    "message": "Estado de la cuenta actualizado exitosamente.",
    "user_id": "8f9a2b1c-3d4e-5f6a-7b8c-9d0e1f2a3b4c",
    "is_active": false
  }
  ```

### 4. `POST /api/v1/admin/users/{user_id}/resend-email`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Success Response (`200 OK`):**
  ```json
  {
    "message": "Correo con credenciales reenviado exitosamente.",
    "user_id": "8f9a2b1c-3d4e-5f6a-7b8c-9d0e1f2a3b4c",
    "email_status": "SENT"
  }
  ```

---

## 6. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Staff User Account Management & Temporary Credential Email Dispatch

  Scenario: Admin successfully creates a doctor account with assigned specialty (Happy Path)
    Given a hospital administrator authenticated with role "admin"
    And a valid active medical specialty ID "3fa85f64-5717-4562-b3fc-2c963f66afa6"
    When the admin sends a POST request to "/api/v1/admin/users" with name "Dr. Carlos Mendoza", email "carlos.mendoza@mificha.com", role "doctor", and specialty ID
    Then the response status code should be 201
    And a new user account is created with "must_change_password" set to true
    And a temporary 12-character password is generated and hashed using Bcrypt
    And an email containing temporary credentials is sent via IEmailService
    And "email_status" should be "SENT"

  Scenario: Doctor creation attempt without assigning a medical specialty (Validation Gate)
    Given a hospital administrator authenticated with role "admin"
    When the admin sends a POST request to "/api/v1/admin/users" with role "doctor" and null "especialidad_id"
    Then the response status code should be 422
    And the response detail should be "Es obligatorio asignar una especialidad médica válida para la cuenta de Doctor"

  Scenario: Staff creation attempt with an already registered email (Duplicate Email Protection)
    Given an existing user registered with email "existing.staff@mificha.com"
    When an admin sends a POST request to "/api/v1/admin/users" using email "existing.staff@mificha.com"
    Then the response status code should be 409
    And the response detail should be "El correo electrónico ya se encuentra registrado"

  Scenario: Account created successfully when email dispatch fails (Resilience Rule)
    Given the email service adapter is configured to simulate network failure
    When an admin sends a POST request to "/api/v1/admin/users" with valid staff data
    Then the user account is created in PostgreSQL and NOT rolled back
    And the response status code should be 201
    And "email_status" should be "PENDING_RETRY"

  Scenario: Admin deactivates a doctor account (Logical Inactivation)
    Given an active staff user account with ID "8f9a2b1c-3d4e-5f6a-7b8c-9d0e1f2a3b4c"
    When the admin sends a PATCH request to "/api/v1/admin/users/8f9a2b1c-3d4e-5f6a-7b8c-9d0e1f2a3b4c/status" with "is_active" false
    Then the user account "is_active" flag becomes false
    And historical logs and past appointments remain intact in the database
    And the response status code should be 200

  Scenario: Non-admin user attempts to create a staff account (RBAC Protection)
    Given an authenticated user with role "doctor" or "patient"
    When the user sends a POST request to "/api/v1/admin/users"
    Then the response status code should be 403
    And the response detail should be "No tiene privilegios de Administrador para gestionar personal"
```

---

## 6. Quality Gate Protocol

1. Run unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_staff_domain.py tests/integration/test_staff_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve test failures.
