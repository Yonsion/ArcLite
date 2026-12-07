"""Core domain models and capability contracts for ArcLite."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal


class DataSourceFormat(str, Enum):
    GDB = "gdb"
    MDB = "mdb"
    GPKG = "gpkg"
    SHP = "shp"
    GEOJSON = "geojson"


class LogicalFieldType(str, Enum):
    SHORT = "SHORT"
    LONG = "LONG"
    BIGINT = "BIGINT"
    FLOAT = "FLOAT"
    DOUBLE = "DOUBLE"
    TEXT = "TEXT"
    DATE = "DATE"
    DATETIME = "DATETIME"
    BLOB = "BLOB"
    GUID = "GUID"


class GeometryKind(str, Enum):
    NONE = "NONE"
    POINT = "POINT"
    MULTIPOINT = "MULTIPOINT"
    LINESTRING = "LINESTRING"
    POLYGON = "POLYGON"
    UNKNOWN = "UNKNOWN"


class DomainType(str, Enum):
    CODED = "CODED"
    RANGE = "RANGE"


@dataclass(frozen=True)
class DomainSpec:
    name: str
    domain_type: DomainType
    field_type: LogicalFieldType
    coded_values: dict[Any, str] | None = None
    min_value: float | None = None
    max_value: float | None = None


@dataclass(frozen=True)
class FieldSpec:
    name: str
    field_type: LogicalFieldType
    alias: str = ""
    width: int = 0
    precision: int = 0
    nullable: bool = True
    default_value: Any = None
    is_system: bool = False
    domain_name: str | None = None


@dataclass(frozen=True)
class EngineCapabilities:
    has_feature_datasets: bool
    has_standalone_tables: bool
    read_aliases: bool
    read_domains: bool
    edit_attributes: bool
    delete_features: bool
    add_fields: bool
    delete_fields: bool
    alter_fields: bool
    edit_geometry: bool
    transactional_rollback: bool
    atomic_file_rewrite: bool
    sql_dialect: str
    max_field_name_bytes: int | None = None
    max_text_width: int = 65535
    reorder_fields: bool = False


@dataclass(frozen=True)
class CrsInfo:
    name: str
    epsg: int | None
    wkt: str
    is_projected: bool
    unit_name: str


@dataclass
class CatalogNode:
    node_id: str
    label: str
    kind: Literal["datasource", "dataset", "layer", "table"]
    layer_name: str | None = None
    geometry_kind: GeometryKind = GeometryKind.NONE
    children: list[CatalogNode] = field(default_factory=list)


@dataclass
class LayerInfo:
    datasource_id: str
    name: str
    alias: str
    dataset_name: str | None
    geometry_kind: GeometryKind
    has_z: bool
    has_m: bool
    feature_count: int
    fid_column: str
    geom_column: str | None
    extent: tuple[float, float, float, float] | None
    crs: CrsInfo | None
    fields: list[FieldSpec]
    domains: dict[str, DomainSpec]
    capabilities: EngineCapabilities


@dataclass
class FeaturePage:
    fids: list[int]
    rows: list[list[Any]]


@dataclass
class EditBatch:
    updates: dict[int, dict[str, Any]] = field(default_factory=dict)
    deletes: list[int] = field(default_factory=list)


@dataclass
class CommitResult:
    committed_updates: int
    committed_deletes: int
    warnings: list[str] = field(default_factory=list)
    backup_path: str | None = None


@dataclass(frozen=True)
class GeometryInfo:
    fid: int
    geom_type: str
    has_z: bool
    has_m: bool
    part_count: int
    vertex_count: int
    area: float | None
    length: float | None
    bbox: tuple[float, float, float, float] | None
    wkt_preview: str
