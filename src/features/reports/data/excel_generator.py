"""OpenPyXL binary Excel (.xlsx) exporter for Hospital Management Reports (B-011)."""

from __future__ import annotations

import io
from datetime import datetime, timezone

from src.features.reports.domain.models import EstadisticasAtencion
from src.features.reports.domain.ports import IReportExporter


class OpenpyxlReportExporter(IReportExporter):
    """Render EstadisticasAtencion into a styled multi-table Excel workbook."""

    def export_excel(self, stats: EstadisticasAtencion) -> bytes:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        ws.title = "Reporte Gerencial"
        ws.views.sheetView[0].showGridLines = True

        title_font = Font(size=14, bold=True, color="1F4E78")
        section_font = Font(size=11, bold=True, color="1F4E78")
        header_fill = PatternFill(
            start_color="1F4E78",
            end_color="1F4E78",
            fill_type="solid",
        )
        header_font = Font(bold=True, color="FFFFFF")

        # Title & Metadata Header Block
        ws["A1"] = "MiFicha Hospital - Reporte Estadístico de Gestión"
        ws["A1"].font = title_font
        ws["A2"] = f"Periodo: {stats.start_date.isoformat()} al {stats.end_date.isoformat()}"
        ws["A3"] = f"Generado: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}"

        # Section 1: KPI Summary Table
        ws["A5"] = "Resumen de Indicadores (KPI)"
        ws["A5"].font = section_font
        ws.append(["Indicador", "Valor"])
        for col_idx in (1, 2):
            cell = ws.cell(row=6, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

        ind = stats.indicators
        pred = stats.wait_prediction
        forecast_label = {
            "model": "Pronostico de espera (modelo)",
            "queue_baseline": "Espera estimada por ritmo de consulta",
            "unavailable": "Pronostico de espera sin historial",
        }[pred.ai_forecast.prediction_source]
        kpi_rows = [
            ("Total Fichas Emitidas", ind.total_issued_tokens, "#,##0"),
            ("Total Atendidos", ind.total_attended, "#,##0"),
            ("Total Inasistencias", ind.total_absent, "#,##0"),
            ("Total Cancelados", ind.total_cancelled, "#,##0"),
            ("Tasa de Asistencia", ind.attendance_rate_percentage / 100.0, "0.0%"),
            ("Tasa de Ausentismo", ind.absenteeism_rate_percentage / 100.0, "0.0%"),
            ("Tasa de Cancelación", ind.cancellation_rate_percentage / 100.0, "0.0%"),
            ("Espera Promedio Histórica", pred.avg_wait_time_minutes, '0.0" min"'),
            (
                forecast_label,
                pred.ml_predicted_wait_time_minutes,
                '0.0" min"',
            ),
        ]
        for label, value, num_fmt in kpi_rows:
            ws.append([label, value])
            val_cell = ws.cell(row=ws.max_row, column=2)
            val_cell.number_format = num_fmt

        # Section 2: Specialty Breakdown Table
        ws.append([])
        section_row = ws.max_row + 1
        ws.cell(row=section_row, column=1, value="Desglose por Especialidad").font = (
            section_font
        )
        headers = [
            "Servicio / Especialidad",
            "Total Fichas",
            "Atendidos",
            "Inasistencias",
            "Cancelados",
            "Espera Promedio (min)",
        ]
        ws.append(headers)
        header_row_idx = ws.max_row
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=header_row_idx, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

        for spec in stats.metrics_by_specialty:
            ws.append(
                [
                    spec.service_name,
                    spec.total_tokens,
                    spec.attended,
                    spec.absent,
                    spec.cancelled,
                    spec.avg_wait_time_minutes,
                ]
            )
            ws.cell(row=ws.max_row, column=6).number_format = '0.0" min"'

        # Auto-fit column widths
        for col_idx in range(1, 7):
            col_letter = get_column_letter(col_idx)
            max_len = 12
            for row_idx in range(1, ws.max_row + 1):
                val = ws.cell(row=row_idx, column=col_idx).value
                if val is not None:
                    max_len = max(max_len, len(str(val)) + 3)
            ws.column_dimensions[col_letter].width = min(max_len, 45)

        buffer = io.BytesIO()
        wb.save(buffer)
        return buffer.getvalue()
