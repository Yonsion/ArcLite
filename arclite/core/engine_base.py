"""Abstract data engine interface and cancellation token contract."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from typing import Any, Iterator

from arclite.core.errors import CancelledError
from arclite.core.models import (
    CatalogNode,
    CommitResult,
    EditBatch,
    FeaturePage,
    FieldSpec,
    GeometryInfo,
    LayerInfo,
)


class CancellationToken:
    """Thread-safe cooperative cancellation token for long-running engine tasks."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise CancelledError("Operation was cancelled.")


class BaseGeoEngine(ABC):
    """Unified abstract interface implemented by OgrEngine and MdbEngine."""

    def __init__(self, path: str, datasource_id: str) -> None:
        self.path = path
        self.datasource_id = datasource_id

    def __enter__(self) -> BaseGeoEngine:
        self.open()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    @abstractmethod
    def open(self) -> None:
        """Open datasource handle."""

    @abstractmethod
    def close(self) -> None:
        """Close datasource handle and release OS locks."""

    @abstractmethod
    def get_catalog(self) -> CatalogNode:
        """Return hierarchical catalog tree for this datasource."""

    @abstractmethod
    def get_layer_info(self, layer_name: str) -> LayerInfo:
        """Return full metadata, fields, domains, CRS, and capabilities for a layer/table."""

    @abstractmethod
    def query_fids(self, layer_name: str, where_sql: str | None = None) -> list[int]:
        """Return ordered FIDs matching optional SQL WHERE clause."""

    @abstractmethod
    def fetch_page(self, layer_name: str, fids: list[int]) -> FeaturePage:
        """Fetch attribute rows for an explicit list of FIDs."""

    @abstractmethod
    def iter_geometries(
        self,
        layer_name: str,
        where_sql: str | None = None,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, bytes | None]]]:
        """Stream (fid, wkb_bytes) batches for spatial indexing & canvas rendering."""

    @abstractmethod
    def iter_features(
        self,
        layer_name: str,
        where_sql: str | None = None,
        fids: list[int] | None = None,
        include_geom: bool = True,
        token: CancellationToken | None = None,
        batch_size: int = 2000,
    ) -> Iterator[list[tuple[int, list[Any], bytes | None, bool]]]:
        """Stream (fid, attr_values, wkb_bytes, had_linearized_curves) for export & upgrade."""

    @abstractmethod
    def get_feature_detail(self, layer_name: str, fid: int) -> tuple[GeometryInfo | None, dict[str, Any]]:
        """Return detailed geometry metadata and full attribute dictionary for one feature."""

    @abstractmethod
    def commit_edits(self, layer_name: str, batch: EditBatch) -> CommitResult:
        """Commit attribute updates and/or feature deletions."""

    @abstractmethod
    def add_fields(self, layer_name: str, fields: list[FieldSpec], insert_after: str | None = None) -> None:
        """Add one or more user fields to a layer/table, optionally after a specific field."""

    @abstractmethod
    def delete_fields(self, layer_name: str, field_names: list[str]) -> None:
        """Delete one or more non-system fields from a layer/table."""

    @abstractmethod
    def alter_field(self, layer_name: str, old_name: str, new_spec: FieldSpec) -> None:
        """Alter an existing field definition."""
