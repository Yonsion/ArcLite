"""Tests for Excel schema dictionary export and batch import preview validation."""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook, load_workbook

from arclite.core.engine_ogr import OgrEngine
from arclite.core.excel_schema import (
    export_blank_template,
    export_schema_to_excel,
    preview_excel_fields,
)


def test_excel_export_and_preview_validation(sample_gdb: Path, tmp_path: Path):
    with OgrEngine(str(sample_gdb), "ds1") as eng:
        info = eng.get_layer_info("Parcels")

    dict_xlsx = tmp_path / "parcels_dict.xlsx"
    export_schema_to_excel(info, dict_xlsx)
    wb = load_workbook(dict_xlsx)
    assert len(wb.sheetnames) == 2
    assert wb.active["A1"].value == "字段名"

    tpl_xlsx = tmp_path / "tpl.xlsx"
    export_blank_template(tpl_xlsx)
    assert tpl_xlsx.exists()

    import_xlsx = tmp_path / "import.xlsx"
    wb_in = Workbook()
    ws = wb_in.active
    ws.append(["字段名", "别名", "类型", "长度", "精度", "可空", "默认值", "说明"])
    ws.append(["NEW_F", "新字段", "Text", 60, 0, "是", "", ""])
    ws.append(["DLBM", "重复字段", "Text", 20, 0, "是", "", ""])
    ws.append(["123BAD", "非法名", "Long", 0, 0, "是", "", ""])
    ws.append(["BAD_W", "坏宽度", "Text", "not_a_number", 0, "是", "", ""])
    wb_in.save(import_xlsx)

    rows = preview_excel_fields(import_xlsx, info.fields, info.capabilities)
    assert [r.status for r in rows] == ["ADD", "SKIP_EXISTING", "ERROR", "ERROR"]
    assert rows[0].spec is not None and rows[0].spec.name == "NEW_F" and rows[0].spec.width == 60
