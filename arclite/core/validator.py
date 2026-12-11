"""Validation rules for field names, table guards, Excel types, and cell values."""

from __future__ import annotations

import datetime
import re
from typing import Any

from arclite.core.errors import ValidationError
from arclite.core.models import (
    DomainSpec,
    DomainType,
    EngineCapabilities,
    FieldSpec,
    LogicalFieldType,
)

_SYSTEM_FIELDS = frozenset({
    "OBJECTID",
    "FID",
    "OID",
    "SHAPE",
    "GEOM",
    "GEOMETRY",
    "SHAPE_LENGTH",
    "SHAPE_AREA",
    "GLOBALID",
})

_SQL_RESERVED_WORDS = frozenset({
    "SELECT", "FROM", "WHERE", "INSERT", "UPDATE", "DELETE", "DROP", "ALTER",
    "CREATE", "TABLE", "INDEX", "VIEW", "JOIN", "INNER", "OUTER", "LEFT",
    "RIGHT", "ON", "AS", "AND", "OR", "NOT", "NULL", "IS", "IN", "BETWEEN",
    "LIKE", "ORDER", "BY", "GROUP", "HAVING", "DISTINCT", "UNION", "ALL",
    "VALUES", "SET", "INTO", "DEFAULT", "PRIMARY", "KEY", "FOREIGN",
    "REFERENCES", "CHECK", "CONSTRAINT", "USER", "DATE", "TIME", "TIMESTAMP",
})

_FIELD_NAME_RE = re.compile(r"^[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*$")

_EXCEL_TYPE_MAP: dict[str, LogicalFieldType] = {
    "SHORT": LogicalFieldType.SHORT,
    "INT16": LogicalFieldType.SHORT,
    "SMALLINT": LogicalFieldType.SHORT,
    "短整型": LogicalFieldType.SHORT,
    "LONG": LogicalFieldType.LONG,
    "INT": LogicalFieldType.LONG,
    "INT32": LogicalFieldType.LONG,
    "INTEGER": LogicalFieldType.LONG,
    "长整型": LogicalFieldType.LONG,
    "整型": LogicalFieldType.LONG,
    "BIGINT": LogicalFieldType.BIGINT,
    "INT64": LogicalFieldType.BIGINT,
    "64位整型": LogicalFieldType.BIGINT,
    "FLOAT": LogicalFieldType.FLOAT,
    "SINGLE": LogicalFieldType.FLOAT,
    "FLOAT32": LogicalFieldType.FLOAT,
    "单精度": LogicalFieldType.FLOAT,
    "DOUBLE": LogicalFieldType.DOUBLE,
    "REAL": LogicalFieldType.DOUBLE,
    "FLOAT64": LogicalFieldType.DOUBLE,
    "双精度": LogicalFieldType.DOUBLE,
    "TEXT": LogicalFieldType.TEXT,
    "STRING": LogicalFieldType.TEXT,
    "VARCHAR": LogicalFieldType.TEXT,
    "文本": LogicalFieldType.TEXT,
    "字符串": LogicalFieldType.TEXT,
    "DATE": LogicalFieldType.DATE,
    "日期": LogicalFieldType.DATE,
    "DATETIME": LogicalFieldType.DATETIME,
    "TIMESTAMP": LogicalFieldType.DATETIME,
    "日期时间": LogicalFieldType.DATETIME,
    "BLOB": LogicalFieldType.BLOB,
    "BINARY": LogicalFieldType.BLOB,
    "二进制": LogicalFieldType.BLOB,
    "GUID": LogicalFieldType.GUID,
    "UUID": LogicalFieldType.GUID,
}


def is_system_field(name: str) -> bool:
    """Return True if field name is a protected Esri/OGR system column."""
    return name.strip().upper() in _SYSTEM_FIELDS


def is_system_table(name: str) -> bool:
    """Return True if table name is a protected MDB/GDB metadata or index table."""
    upper = name.strip().upper()
    return (
        upper.startswith("GDB_")
        or upper.startswith("MSYS")
        or upper.endswith("_SHAPE_INDEX")
    )


def normalize_excel_field_type(raw: str) -> LogicalFieldType:
    """Parse an English or Chinese Excel type label into LogicalFieldType."""
    key = (raw or "").strip().upper()
    if key in _EXCEL_TYPE_MAP:
        return _EXCEL_TYPE_MAP[key]
    raise ValidationError(f"Unsupported field type in Excel: {raw!r}")


def validate_field_spec(
    spec: FieldSpec,
    existing_names: set[str],
    capabilities: EngineCapabilities,
    *,
    unchanged_name: str | None = None,
) -> list[str]:
    """校验待新增或修改的字段定义，检查命名规范、保留字及格式约束。

    参数：
        spec (FieldSpec): 待校验的字段定义。
        existing_names (set[str]): 当前图层已存在的其他字段名集合。
        capabilities (EngineCapabilities): 当前数据源引擎能力描述。
        unchanged_name (str | None): 修改字段时的原始字段名；若未改名则豁免历史字段名保留字与格式限制。

    返回：
        list[str]: 校验错误信息列表，为空表示通过。
    """
    errors: list[str] = []
    name = (spec.name or "").strip()
    if not name:
        errors.append("字段名不能为空。")
        return errors

    if is_system_field(name):
        errors.append(f"字段名 '{name}' 为系统保留字段，禁止新建或修改。")

    is_renamed = unchanged_name is None or name != unchanged_name
    if is_renamed:
        if name.upper() in _SQL_RESERVED_WORDS:
            errors.append(f"字段名 '{name}' 为 SQL 保留字，请更换名称。")
        if not _FIELD_NAME_RE.match(name):
            errors.append(f"字段名 '{name}' 非法：必须以字母、下划线或中文开头，且仅包含字母、数字、下划线或中文。")

        if capabilities.max_field_name_bytes is not None:
            byte_len = len(name.encode("utf-8"))
            if byte_len > capabilities.max_field_name_bytes:
                errors.append(
                    f"字段名 '{name}' UTF-8 字节长度 ({byte_len}) 超过当前格式上限 ({capabilities.max_field_name_bytes} 字节)。"
                )
        elif len(name) > 64:
            errors.append(f"字段名 '{name}' 长度 ({len(name)}) 超过 64 字符限制。")

    existing_lower = {e.lower() for e in existing_names}
    if name.lower() in existing_lower:
        errors.append(f"字段 '{name}' 已存在（不区分大小写）。")

    if spec.field_type == LogicalFieldType.TEXT:
        width = spec.width
        if width < 0 or (width > 0 and width > capabilities.max_text_width and is_renamed):
            errors.append(
                f"文本字段宽度 ({width}) 超出范围 (1..{capabilities.max_text_width})。"
            )
        elif width > capabilities.max_text_width and unchanged_name is None:
            errors.append(
                f"文本字段宽度 ({width}) 超出范围 (1..{capabilities.max_text_width})。"
            )
    return errors


def _parse_date(val: Any) -> datetime.date | None:
    if isinstance(val, datetime.datetime):
        return val.date()
    if isinstance(val, datetime.date):
        return val
    if isinstance(val, str):
        text = val.strip()
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.datetime.strptime(text[:10], fmt).date()
            except ValueError:
                continue
    return None


def _parse_datetime(val: Any) -> datetime.datetime | None:
    if isinstance(val, datetime.datetime):
        return val
    if isinstance(val, datetime.date):
        return datetime.datetime(val.year, val.month, val.day)
    if isinstance(val, str):
        text = val.strip().replace("/", "-")
        try:
            return datetime.datetime.fromisoformat(text)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.datetime.strptime(text, fmt)
            except ValueError:
                continue
    return None


def validate_cell_value(
    value: Any,
    field: FieldSpec,
    domain: DomainSpec | None,
) -> tuple[bool, Any, str]:
    """Validate and coerce an edited cell value. Returns (ok, coerced_value, error_msg)."""
    if field.is_system or is_system_field(field.name):
        return False, value, f"系统字段 '{field.name}' 只读。"
    if field.field_type == LogicalFieldType.BLOB:
        return False, value, "二进制 BLOB 字段不支持编辑。"

    if value is None or (isinstance(value, str) and value.strip() == ""):
        if not field.nullable:
            return False, None, f"字段 '{field.name}' 不允许为空 (NULL)。"
        return True, None, ""

    coerced: Any = value
    ft = field.field_type
    try:
        if ft == LogicalFieldType.SHORT:
            coerced = int(str(value).strip())
            if not (-32768 <= coerced <= 32767):
                return False, value, f"Short 整型超出范围 (-32768..32767): {coerced}"
        elif ft == LogicalFieldType.LONG:
            coerced = int(str(value).strip())
            if not (-2147483648 <= coerced <= 2147483647):
                return False, value, f"Long 整型超出范围 (-2147483648..2147483647): {coerced}"
        elif ft == LogicalFieldType.BIGINT:
            coerced = int(str(value).strip())
        elif ft in (LogicalFieldType.FLOAT, LogicalFieldType.DOUBLE):
            coerced = float(str(value).strip())
        elif ft == LogicalFieldType.TEXT:
            coerced = str(value)
            if field.width and len(coerced) > field.width:
                return False, value, f"文本长度 ({len(coerced)}) 超过字段宽度 ({field.width})。"
        elif ft == LogicalFieldType.GUID:
            coerced = str(value).strip()
            if len(coerced) > 38:
                return False, value, "GUID 长度不能超过 38 个字符。"
        elif ft == LogicalFieldType.DATE:
            parsed_d = _parse_date(value)
            if parsed_d is None:
                return False, value, f"无效日期格式 (期望 YYYY-MM-DD): {value!r}"
            coerced = parsed_d
        elif ft == LogicalFieldType.DATETIME:
            parsed_dt = _parse_datetime(value)
            if parsed_dt is None:
                return False, value, f"无效日期时间格式 (期望 YYYY-MM-DD HH:MM:SS): {value!r}"
            coerced = parsed_dt
    except (ValueError, TypeError):
        return False, value, f"无法将 {value!r} 转换为 {ft.value} 类型。"

    if domain is not None:
        if domain.domain_type == DomainType.CODED and domain.coded_values is not None:
            if coerced not in domain.coded_values and str(coerced) not in {
                str(k) for k in domain.coded_values
            }:
                return False, value, f"值 {coerced!r} 不在编码值域 '{domain.name}' 允许范围内。"
        elif domain.domain_type == DomainType.RANGE:
            try:
                num = float(coerced)
            except (TypeError, ValueError):
                return False, value, f"值 {coerced!r} 无法与范围值域 '{domain.name}' 比较。"
            if domain.min_value is not None and num < domain.min_value:
                return False, value, f"值 {num} 小于值域 '{domain.name}' 下限 {domain.min_value}。"
            if domain.max_value is not None and num > domain.max_value:
                return False, value, f"值 {num} 大于值域 '{domain.name}' 上限 {domain.max_value}。"

    return True, coerced, ""
