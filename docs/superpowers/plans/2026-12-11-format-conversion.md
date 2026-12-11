# GDB / MDB / Shapefile 全向格式互转实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 ArcLite 构建 GDB、MDB、Shapefile（兼顾 GPKG）全向格式互转能力，提供严格预检、双引擎 MDB 写入（ArcMap 10.x `arcpy` 优先 + 空白 10.x 模板 `pyodbc` 回退）以及全面整合的桌面 UI 入口。

**Architecture:** 新增 `esri_shape_encoder`、`arcgis_locator`、`mdb_writer` 与 `format_converter` 四个核心模块，扩展 `data_exporter` 与 `AppSettings`，并在 UI 层提供统一 `FormatConvertDialog`、扩展 `ExportDialog` 并整合 `MainWindow` / `CatalogTreeWidget` / `LayerTabWidget`。所有写入先落临时路径、经预检拦截非法命名/字段超长/纯属性表转 SHP 等冲突后再原子替换目标，确保失败或取消零半成品残留。

**Tech Stack:** Python 3.11、GDAL/OGR 3.x、PySide6、pyodbc（64 位 Access 驱动）、Shapely、ArcGIS Desktop 10.x 32 位 Python 2.7 `arcpy`（可选子进程）。

**Spec:** [2026-12-11-format-conversion-design.md](file:///d:/workspace/codex/ArcLite/docs/superpowers/specs/2026-12-11-format-conversion-design.md)

## Global Constraints

- 全程中文注释、中文日志、完整的类与方法中文文档注释（说明用途、用法、参数类型及含义、返回值）。
- 目标为 `.shp` 时默认 UTF-8 + `.cpg`（可选 `GB18030`），按所选编码严格校验非系统字段名 ≤ 10 字节，超长或勾选纯属性表直接预检报错拦截。
- 目标为 `.gdb` / `.mdb` 时仅新建输出（已存在需勾选覆盖才原子替换）；多 SHP 合并时非法文件名/重名/同要素集 CRS 不一致均严格预检报错，不静默改名。
- 输出 `.mdb` 优先自动探测本机 ArcMap 10.x `arcpy` 子进程，未检测到时自动回退至 `assets/template_arcgis10.mdb` + `pyodbc` + `esri_shape_encoder`。

## Review Focus

- 多部件带洞面（MultiPolygon with holes）经 `encode_esri_shape` 编码后，环方向（外环顺时针、内洞逆时针）及包络框需与 ArcMap 10.8 和 `decode_esri_shape` 完全一致。
- `arcpy` 子进程在 Windows 中文路径、中文图层名/字段别名下通过 UTF-8 JSON 参数传递，避免 Python 2.7 控制台编码乱码或 `UnicodeDecodeError`。
- 覆盖已存在的 `.gdb` / `.mdb` / `.shp` 时若中途报错或取消，原文件必须完好无损且临时文件被清理干净。
- 单图层导出 `.shp` / `.gdb` / `.mdb` 时，`FILTERED` 与 `SELECTED` 范围必须仅导出对应要素子集，不能泄露全量记录。
- 免打开磁盘文件转换模式在关闭引擎时必须释放所有文件句柄，防止 Windows 上 `.gdb` / `.mdb` 锁文件残留。

---

### Task 1: 内置空白 ArcGIS 10.x 模板与 `esri_shape_encoder`

**Files:**
- Create: `assets/template_arcgis10.mdb`（已通过本机 ArcGIS 10.8 生成）
- Create: `arclite/core/esri_shape_encoder.py`
- Test: `tests/test_esri_shape_encoder.py`

**Interfaces:**
- Consumes: `arclite.core.models.GeometryKind`、`arclite.core.esri_shape_decoder.decode_esri_shape`
- Produces: `encode_esri_shape(wkb: bytes | None, target_kind: GeometryKind | None = None, force_z: bool = False, force_m: bool = False) -> EncodedShape`（含 `blob: bytes | None`, `shape_type: int`, `bbox: tuple[float, float, float, float] | None`, `length: float`, `area: float`）

- [ ] **Step 1**: 在 `tests/test_esri_shape_encoder.py` 编写 2D/Z/M 的 Point、MultiPoint、Polyline（单/多部件）、Polygon（单/多部件含内洞与环序校正）编码后经 `decode_esri_shape` 往返验证的失败测试。
- [ ] **Step 2**: 运行 pytest 确认 RED（模块未定义）。
- [ ] **Step 3**: 实现 `arclite/core/esri_shape_encoder.py`。
- [ ] **Step 4**: 运行 pytest 确认 GREEN。

---

### Task 2: `arcgis_locator` 与双引擎 `mdb_writer`

**Files:**
- Create: `arclite/core/arcgis_locator.py`
- Create: `arclite/core/mdb_writer.py`
- Modify: `arclite/utils/settings.py`（增加 `arcgis_python_path: str = ""`）
- Test: `tests/test_mdb_writer.py`

**Interfaces:**
- Consumes: `arclite.core.esri_shape_encoder.encode_esri_shape`、`arclite.core.models.*`、`arclite.utils.odbc_checker.is_access_driver_ready`
- Produces:
  - `detect_arcgis10_python(custom_path: str | None = None) -> ArcGis10Info | None`
  - `find_mdb_template() -> Path`
  - `MdbLayerSource` 数据结构（描述待写入的 `LayerInfo` + 要素迭代器）
  - `write_layers_to_mdb(sources: list[MdbLayerSource], target_path: Path, *, mode: Literal["auto", "arcpy", "pyodbc"] = "auto", arcgis_python: str | None = None, overwrite: bool = False, progress_cb=None, token=None) -> MdbWriteResult`

- [ ] **Step 1**: 在 `tests/test_mdb_writer.py` 编写测试：
  - `detect_arcgis10_python` 探测逻辑与非法路径拒绝；
  - `pyodbc` 回退引擎将含要素集、PolygonZ/Point、字段别名、值域与纯属性表的源写入 `.mdb`，并用 `MdbEngine` 读回校验全部结构、要素、别名、值域、CRS；
  - 若本机存在 ArcGIS 10.8，额外验证：① `arcpy` 主引擎写入 `.mdb` 后被 `MdbEngine` 完整读回；② `pyodbc` 回退引擎写入的 `.mdb` 能被真实 `arcpy` 正常 `Describe` 与 `SearchCursor` 读取！
- [ ] **Step 2**: 运行 pytest 确认 RED。
- [ ] **Step 3**: 实现 `arclite/core/arcgis_locator.py`、`arclite/core/mdb_writer.py` 及 `arclite/utils/settings.py`。
- [ ] **Step 4**: 运行 pytest 确认 GREEN。

---

### Task 3: 统一格式转换引擎 `format_converter` 与 `data_exporter` 扩展

**Files:**
- Create: `arclite/core/format_converter.py`
- Modify: `arclite/core/data_exporter.py`（扩展支持 `shp` / `gdb` / `mdb`）
- Test: `tests/test_format_converter.py`

**Interfaces:**
- Consumes: `arclite.core.engine_ogr.OgrEngine`、`arclite.core.engine_mdb.MdbEngine`、`arclite.core.mdb_writer.write_layers_to_mdb`、`arclite.core.mdb_upgrader._add_domain_to_gdb`、`arclite.core.mdb_upgrader._ogr_geom_type`
- Produces:
  - `ConversionInputItem`、`ConversionOptions`、`ConversionReport`
  - `inspect_conversion_sources(paths: list[Path]) -> list[SourceLayerCandidate]`（支持单 `.gdb`/`.mdb`/`.gpkg`、多 `.shp` 或文件夹扫描）
  - `preflight_validate_conversion(items: list[ConversionInputItem], target_path: Path, options: ConversionOptions) -> list[str]`
  - `convert_sources(items: list[ConversionInputItem], target_path: Path, options: ConversionOptions, *, progress_cb=None, token=None) -> ConversionReport`
  - `convert_engine_layers(source_engine: BaseGeoEngine, layer_names: list[str], target_path: Path, options: ConversionOptions, *, progress_cb=None, token=None) -> ConversionReport`

- [ ] **Step 1**: 在 `tests/test_format_converter.py` 编写覆盖全向 6 种互转（`GDB ↔ MDB ↔ SHP`）、多 SHP 合并进 GDB/MDB（含目标要素集）、严格预检拦截（SHP > 10 字节字段名、纯属性表转 SHP、非法 SHP 文件名、重名冲突、未勾选覆盖、同要素集 CRS 不一致）、原子覆盖失败保留原文件，以及 `export_layer_data` 导出 `.shp`/`.gdb`/`.mdb`（含 `FILTERED`/`SELECTED` 范围）的失败测试。
- [ ] **Step 2**: 运行 pytest 确认 RED。
- [ ] **Step 3**: 实现 `arclite/core/format_converter.py` 并扩展 `arclite/core/data_exporter.py`。
- [ ] **Step 4**: 运行 pytest 确认 GREEN。

---

### Task 4: UI 整合（`FormatConvertDialog`、`ExportDialog`、`CatalogTreeWidget`、`MainWindow`、`LayerTabWidget`）

**Files:**
- Create: `arclite/ui/dialogs/format_convert_dialog.py`
- Modify: `arclite/ui/dialogs/export_dialog.py`
- Modify: `arclite/ui/catalog_tree.py`
- Modify: `arclite/ui/layer_tab.py`
- Modify: `arclite/ui/main_window.py`
- Modify: `arclite/ui/theme.py`（增加 `convert` SVG 图标）
- Test: `tests/test_format_convert_ui.py`

- [ ] **Step 1**: 在 `tests/test_format_convert_ui.py` 编写 UI 测试，覆盖：
  - `FormatConvertDialog` 已挂载模式与磁盘文件模式切换、目标格式切换（`.gdb` / `.mdb` / `.shp` / `.gpkg`）、SHP 编码选项与 MDB 写入引擎状态显示；
  - `ExportDialog` 新增 `.shp` / `.gdb` / `.mdb` 选项及路径后缀同步；
  - `MainWindow` 顶部“工具 -> 格式转换...”菜单项与目录树右键菜单信号连接。
- [ ] **Step 2**: 运行 pytest 确认 RED。
- [ ] **Step 3**: 实现 UI 弹窗与全面整合。
- [ ] **Step 4**: 运行完整 `pytest` 套件验证全部用例通过。
