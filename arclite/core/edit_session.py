"""Safe in-memory attribute edit session with dirty tracking, validation, and reconciliation."""

from __future__ import annotations

from typing import Any, Iterable

from arclite.core.errors import ValidationError
from arclite.core.models import EditBatch, FieldSpec, LayerInfo
from arclite.core.validator import validate_cell_value


class EditSession:
    """Tracks dirty cell edits and pending row deletions before transactional/atomic save."""

    def __init__(self) -> None:
        self.is_active: bool = False
        self._dirty_cells: dict[tuple[int, str], Any] = {}
        self._originals: dict[tuple[int, str], Any] = {}
        self._deleted_fids: set[int] = set()

    def has_dirty(self) -> bool:
        return bool(self._dirty_cells or self._deleted_fids)

    def dirty_count(self) -> int:
        return len(self._dirty_cells) + len(self._deleted_fids)

    def is_deleted(self, fid: int) -> bool:
        return fid in self._deleted_fids

    @property
    def deleted_fids(self) -> set[int]:
        return set(self._deleted_fids)

    def set_cell(self, fid: int, field_name: str, original_value: Any, new_value: Any) -> None:
        key = (fid, field_name)
        if key not in self._originals:
            self._originals[key] = original_value
        if new_value == self._originals[key]:
            self._dirty_cells.pop(key, None)
            self._originals.pop(key, None)
        else:
            self._dirty_cells[key] = new_value

    def mark_deleted(self, fids: Iterable[int]) -> None:
        for fid in fids:
            self._deleted_fids.add(int(fid))

    def unmark_deleted(self, fids: Iterable[int]) -> None:
        for fid in fids:
            self._deleted_fids.discard(int(fid))

    def get_cell_override(self, fid: int, field_name: str) -> tuple[bool, Any]:
        key = (fid, field_name)
        if key in self._dirty_cells:
            return True, self._dirty_cells[key]
        return False, None

    def validate_all(self, layer_info: LayerInfo) -> list[tuple[int, str, str]]:
        field_map: dict[str, FieldSpec] = {f.name: f for f in layer_info.fields}
        errors: list[tuple[int, str, str]] = []
        for (fid, fname), val in self._dirty_cells.items():
            if fid in self._deleted_fids:
                continue
            fspec = field_map.get(fname)
            if fspec is None:
                errors.append((fid, fname, f"未知字段 '{fname}'"))
                continue
            dom = layer_info.domains.get(fspec.domain_name) if fspec.domain_name else None
            ok, _, msg = validate_cell_value(val, fspec, dom)
            if not ok:
                errors.append((fid, fname, msg))
        return errors

    def build_batch(self, layer_info: LayerInfo) -> EditBatch:
        errs = self.validate_all(layer_info)
        if errs:
            fid, fname, msg = errs[0]
            raise ValidationError(f"OID {fid} 字段 {fname} 校验失败: {msg}")
        field_map = {f.name: f for f in layer_info.fields}
        updates: dict[int, dict[str, Any]] = {}
        for (fid, fname), raw_val in self._dirty_cells.items():
            if fid in self._deleted_fids:
                continue
            fspec = field_map[fname]
            dom = layer_info.domains.get(fspec.domain_name) if fspec.domain_name else None
            _, coerced, _ = validate_cell_value(raw_val, fspec, dom)
            updates.setdefault(fid, {})[fname] = coerced
        return EditBatch(updates=updates, deletes=sorted(self._deleted_fids))

    def reconcile_partial_commit(self, committed_fids: list[int]) -> None:
        committed_set = set(committed_fids)
        for key in [k for k in self._dirty_cells if k[0] in committed_set]:
            self._dirty_cells.pop(key, None)
            self._originals.pop(key, None)
        self._deleted_fids -= committed_set

    def assert_clean_for_schema_change(self) -> None:
        if self.has_dirty():
            raise ValidationError(
                f"当前图层存在 {self.dirty_count()} 项未保存的属性编辑，请先保存或撤销后再修改表结构。"
            )

    def revert_all(self) -> None:
        self._dirty_cells.clear()
        self._originals.clear()
        self._deleted_fids.clear()
