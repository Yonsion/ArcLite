"""Excel data dictionary export, blank template, and batch field import preview."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from arclite.core.models import EngineCapabilities, FieldSpec, LayerInfo, LogicalFieldType
from arclite.core.validator import is_system_field, normalize_excel_field_type, validate_field_spec

_HEADERS = ["字段名", "别名", "类型", "长度", "精度", "可空", "默认值", "说明"]


@dataclass(frozen=True)
class ExcelImportRow:
    row_index: int
    spec: FieldSpec | None
    status: Literal["ADD", "SKIP_EXISTING", "ERROR"]
    message: str


def _style_header(ws) -> None:
    ws.append(_HEADERS)
    fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    font = Font(color="FFFFFF", bold=True)
    for cell in ws[1]:
        cell.fill = fill
        cell.font = font
    ws.freeze_panes = "A2"


def _add_guide_sheet(wb: Workbook) -> None:
    ws = wb.create_sheet("填写规范")
    ws.append(["项目", "允许值或说明"])
    ws.append(["类型", "Short / Long / BigInt / Float / Double / Text / Date / DateTime / GUID (也支持中文如 短整型/文本/双精度)"])
    ws.append(["长度", "仅对 Text 有效，默认 50；Shapefile 上限 254"])
    ws.append(["可空", "是 / 否 / True / False / 1 / 0"])
    ws.append(["系统字段", "OBJECTID, FID, SHAPE, SHAPE_Length, SHAPE_Area, GlobalID 等系统字段会自动跳过或禁止导入"])


def export_schema_to_excel(layer_info: LayerInfo, output_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "表结构字典"
    _style_header(ws)
    for f in layer_info.fields:
        note = "系统字段" if f.is_system else (f"值域: {f.domain_name}" if f.domain_name else "")
        ws.append([
            f.name,
            f.alias,
            f.field_type.value,
            f.width,
            f.precision,
            "是" if f.nullable else "否",
            "" if f.default_value is None else str(f.default_value),
            note,
        ])
    _add_guide_sheet(wb)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_path))


def export_blank_template(output_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "建表字段模板"
    _style_header(ws)
    ws.append(["XZQDM", "行政区代码", "Text", 12, 0, "否", "", "示例文本字段"])
    ws.append(["TBMJ", "图斑面积", "Double", 0, 2, "是", "", "示例数值字段"])
    _add_guide_sheet(wb)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_path))


def preview_excel_fields(
    excel_path: Path,
    existing_fields: list[FieldSpec],
    capabilities: EngineCapabilities,
) -> list[ExcelImportRow]:
    wb = load_workbook(str(excel_path), read_only=True, data_only=True)
    ws = wb.active
    existing_lower = {f.name.lower() for f in existing_fields}
    seen_in_file: set[str] = set()
    results: list[ExcelImportRow] = []

    for r_idx, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        if not row or all(v is None or str(v).strip() == "" for v in row):
            continue
        name = str(row[0] or "").strip()
        alias = str(row[1] or "").strip() if len(row) > 1 and row[1] is not None else ""
        raw_type = str(row[2] or "Text").strip() if len(row) > 2 else "Text"
        try:
            width = int(row[3]) if len(row) > 3 and row[3] not in (None, "") else 0
            precision = int(row[4]) if len(row) > 4 and row[4] not in (None, "") else 0
        except (ValueError, TypeError):
            results.append(ExcelImportRow(r_idx, None, "ERROR", "长度或精度必须为有效整数"))
            continue
        raw_null = str(row[5] or "是").strip().lower() if len(row) > 5 and row[5] is not None else "是"
        nullable = raw_null not in ("否", "false", "0", "n", "no")
        default_val = row[6] if len(row) > 6 and row[6] not in (None, "") else None

        if name.lower() in existing_lower or is_system_field(name):
            results.append(ExcelImportRow(r_idx, None, "SKIP_EXISTING", f"字段 '{name}' 已存在或为系统字段，将跳过"))
            continue
        if name.lower() in seen_in_file:
            results.append(ExcelImportRow(r_idx, None, "ERROR", f"模板内存在重复字段名 '{name}'"))
            continue

        try:
            ltype = normalize_excel_field_type(raw_type)
        except Exception as exc:
            results.append(ExcelImportRow(r_idx, None, "ERROR", str(exc)))
            continue

        if ltype == LogicalFieldType.TEXT and width <= 0:
            width = 50
        spec = FieldSpec(
            name=name,
            field_type=ltype,
            alias=alias,
            width=width,
            precision=precision,
            nullable=nullable,
            default_value=default_val,
        )
        errs = validate_field_spec(spec, existing_lower | seen_in_file, capabilities)
        if errs:
            results.append(ExcelImportRow(r_idx, None, "ERROR", "; ".join(errs)))
        else:
            seen_in_file.add(name.lower())
            results.append(ExcelImportRow(r_idx, spec, "ADD", "校验通过"))
    wb.close()
    return results
