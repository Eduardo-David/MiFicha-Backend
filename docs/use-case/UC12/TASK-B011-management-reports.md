# Task Spec: TASK-B011 - Implement Management Statistics & Executive Hospital Reports API

- **Task ID:** `B-011`
- **Feature Target:** Management Statistics & Executive Hospital Reports (`CU-12`)
- **Traceability Link:** `CU-12` (in `Caso de Uso: CU-12 - Consultar Reportes Estadísticos de Gestión Hospitalaria`), `task-index.md` (Task B-011)
- **Target Audience:** Autonomous AI Agent / Developer Team
- **Prerequisites:** Task `A-002` (PostgreSQL Schemas), Task `A-004` (JWT Auth with 'admin' role), Task `B-001` (Services & Specialties), Task `B-006` (Doctor Consultation Flow)

---

## 1. Context & Objective

The objective of this task is to implement the backend domain logic, statistical aggregation services, local predictive ML modeling, and API endpoints for hospital administrators to query and export management reports (`CU-12`).

The system calculates key hospital metrics for selected date ranges, including total tokens issued (including active, completed, absent, and cancelled tokens), attendance rate (%), absenteeism rate (%), cancellation rate (%), demand broken down by specialty, and average patient wait times.

Wait times are computed strictly from token creation (`created_at`) until the patient is called by the doctor (`called_at`), ignoring tokens that have not been called yet (`called_at IS NULL`). Additionally, the domain service integrates a lightweight, open-source local Machine Learning model (using pre-installed `scikit-learn` / `numpy` linear regression) to project predicted wait times based on historical trends without incurring external API costs.

The backend exposes JSON endpoints for frontend analytics dashboards and generates downloadable Excel spreadsheets (`.xlsx`) using `openpyxl`. Visual chart rendering (bars, pie charts, lines) is strictly **Out of Scope** for this backend task.

---

## 2. Allowed Workspace & Boundary Restrictions

### Permitted Modifications / Creations:
- `src/reports/domain/models.py` (Pure domain metrics DTOs: `EstadisticasAtencion`, `IndicadorAusentismo`, `PrediccionTiempoEspera`)
- `src/reports/application/generate_reports_use_case.py` (Application use cases for statistical calculation, ML wait time prediction, and Excel generation)
- `src/reports/infrastructure/db/analytics_repository.py` (Optimized SQL aggregation queries in SQLModel/PostgreSQL)
- `src/reports/infrastructure/adapters/excel_generator.py` (Excel `.xlsx` document generator using `openpyxl`)
- `src/reports/infrastructure/api/routes.py` (Admin FastAPI HTTP endpoints `/api/v1/admin/reports/...`)
- `tests/unit/test_reports_domain.py` (Unit tests for metric formulas, ML prediction, and validation)
- `tests/integration/test_reports_api.py` (Integration tests for summary API and Excel export)

### Strictly Forbidden Boundaries:
- **DO NOT** modify pure domain models in `/src/users/`, `/src/services/`, or `/src/appointments/` (read-only).
- **DO NOT** write image generation code (matplotlib/seaborn PNGs) or frontend Web UI chart components.
- **DO NOT** call external cloud AI APIs (OpenAI, Anthropic, Gemini web APIs). ML predictive models must run 100% locally and offline using pre-installed `scikit-learn` / `numpy`.

---

## 3. Technical Specifications & Business Formulas

### A. Business Logic & Statistical Formulas
1. **Total Issued Tokens Base (`total_issued_tokens`):** Includes ALL tokens created in the time window (`EN_ESPERA`, `ATENDIENDO`, `ATENDIDO`, `NO_ATENDIDO`, `CANCELADA_POR_USUARIO`).
2. **Attendance Rate (%):** `(total_attended / total_issued_tokens) * 100`.
3. **Absenteeism Rate (%):** `(total_absent / total_issued_tokens) * 100` (`RN-04` / `RN-07`).
4. **Cancellation Rate (%):** `(total_cancelled / total_issued_tokens) * 100` (`RN-05`).
5. **Actual Average Wait Time (Minutes):** Calculated ONLY for tokens where `called_at IS NOT NULL`:
   $$\text{wait\_time} = \text{called\_at} - \text{created\_at}$$
   $$\text{avg\_wait\_time\_minutes} = \text{AVG}(\text{wait\_time})$$
   *Tokens with `called_at IS NULL` MUST be excluded from the average calculation.*
6. **Local Machine Learning Predictive Wait Time Model:**
   - Evaluates historical wait times grouped by hour of day and day of week.
   - Fits a local `scikit-learn` `LinearRegression` or `Ridge` model on historical `(hour_of_day, specialty_id)` -> `wait_minutes`.
   - Returns a `predicted_next_token_wait_minutes` value alongside actual historical averages.

### B. Excel Spreadsheet Export (`.xlsx`)
- Utilizes `openpyxl` to build structured workbooks containing:
  - Header block with hospital name, report title, date range, and generation timestamp.
  - KPI Summary Table (Totals, Percentages, Averages, ML Predictions).
  - Breakdown Table by Specialty (Service Name, Issued, Attended, Absent, Cancelled, Avg Wait Time).
  - Auto-styled column widths, header fills, number formatting (`0.0%`, `0.0 min`), and gridlines enabled.

---

## 4. API Endpoints Specification

### 1. `GET /api/v1/admin/reports/summary`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Query Parameters:**
  - `start_date` (date, mandatory, ISO format `YYYY-MM-DD`)
  - `end_date` (date, mandatory, ISO format `YYYY-MM-DD`)
  - `service_id` (UUID, optional filter)
- **Validation:** If `start_date > end_date`, raises `InvalidDateRangeError` (`HTTP 422 Unprocessable Entity`).
- **Response `200 OK`:**
  ```json
  {
    "period": {
      "start_date": "2026-11-01",
      "end_date": "2026-12-01"
    },
    "total_issued_tokens": 1500,
    "total_attended": 1200,
    "total_absent": 150,
    "total_cancelled": 150,
    "attendance_rate_percentage": 80.0,
    "absenteeism_rate_percentage": 10.0,
    "cancellation_rate_percentage": 10.0,
    "avg_wait_time_minutes": 14.5,
    "ml_predicted_wait_time_minutes": 15.2,
    "metrics_by_specialty": [
      {
        "service_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
        "service_name": "Pediatría",
        "total_tokens": 500,
        "attended": 450,
        "absent": 30,
        "cancelled": 20,
        "avg_wait_time_minutes": 12.0
      }
    ]
  }
  ```

### 2. `GET /api/v1/admin/reports/export`
- **Security:** Requires Bearer Token with `role == 'admin'`.
- **Query Parameters:**
  - `start_date` (date, mandatory)
  - `end_date` (date, mandatory)
  - `format` (string, default `"xlsx"`)
- **Response `200 OK`:** Binary stream of `.xlsx` file (`Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`, `Content-Disposition: attachment; filename=management_report_2026-11-01_2026-12-01.xlsx`).

---

## 5. Acceptance Criteria (BDD / Gherkin)

```gherkin
Feature: Hospital Management Statistics & Report Generation

  Scenario: Hospital admin queries report summary for a valid date range (Happy Path)
    Given a hospital database containing appointment records
    When an admin sends a GET request to "/api/v1/admin/reports/summary" with "start_date=2026-11-01" and "end_date=2026-12-01"
    Then the system returns HTTP status code 200
    And total_issued_tokens includes all tokens (attended, absent, cancelled, waiting)
    And attendance_rate_percentage and absenteeism_rate_percentage are accurately calculated
    And avg_wait_time_minutes is calculated strictly from created_at to called_at
    And ml_predicted_wait_time_minutes provides a local regression projection

  Scenario: Exclusion of uncalled tokens from wait time average (Null Guard Rule)
    Given appointment tokens in state "EN_ESPERA" where "called_at" is null
    When the wait time statistics are computed
    Then uncalled tokens are excluded from the avg_wait_time_minutes calculation
    And uncalled tokens do not cause zero-time skew or calculation errors

  Scenario: Admin exports management report as an Excel spreadsheet (.xlsx)
    Given valid appointment data for a date range
    When an admin requests GET "/api/v1/admin/reports/export?start_date=2026-11-01&end_date=2026-12-01&format=xlsx"
    Then the system returns HTTP status code 200
    And the response Content-Type is "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    And the binary payload contains a valid openpyxl-generated workbook with KPI summary and specialty breakdown

  Scenario: Requesting report with invalid date range (Validation Gate)
    Given an admin user
    When the admin requests GET "/api/v1/admin/reports/summary" with "start_date=2026-12-05" and "end_date=2026-11-01"
    Then the system returns HTTP status code 422
    And the response detail should be "La fecha de inicio no puede ser posterior a la fecha de fin"

  Scenario: Non-admin user attempts access (RBAC Protection)
    Given an authenticated user with role "patient" or "doctor"
    When the user requests GET "/api/v1/admin/reports/summary"
    Then the system returns HTTP status code 403
```

---

## 6. Quality Gate Protocol

1. Run unit and integration tests inside Docker:
   ```bash
   docker compose exec backend pytest tests/unit/test_reports_domain.py tests/integration/test_reports_api.py
   ```
2. **Quality Rule:** The AI Agent is permitted a maximum of **THREE (3) attempts** to resolve test failures.
