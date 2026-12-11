# GDB / MDB / Shapefile 全向格式互转设计文档

- **日期**：2026-12-11
- **状态**：已确认（待执行实现计划）
- **适用范围**：ArcLite 桌面端（Windows 64 位，Python 3.11 + PySide6 + GDAL/OGR + pyodbc）

---

## 1. 目标与背景

用户需要在 ArcLite 中实现 **File Geodatabase (`.gdb`)、Personal Geodatabase (`.mdb`)、Shapefile (`.shp`)** 之间的**全向 6 种格式互转**（同时兼容保留 `.gpkg`），覆盖日常 GIS 生产中最常见的三类场景：

1. **整库 / 多图层互转**：`GDB ↔ MDB`、`GDB/MDB → 多 SHP`、`多 SHP / 整文件夹 → GDB/MDB`（以及兼容 `.gpkg`）。
2. **单图层按范围导出/转换**：在图层标签页“导出...”弹窗中支持按**全部 / 当前 SQL 筛选 / 当前选中记录**导出为 `.shp` / `.gdb` / `.mdb`（与现有 `.xlsx` / `.csv` / `.geojson` / `.gpkg` 并列）。
3. **免打开直接转换**：既支持在目录树右键已挂载数据源/图层直接发起转换，也支持从顶部菜单/工具栏直接选取磁盘文件或文件夹批量互转，无需先加载进工作区。

---

## 2. 架构与选型

### 2.1 整体转换矩阵

| 源格式 | 目标格式 | 执行路径 |
| :--- | :--- | :--- |
| `.gdb` / `.gpkg` / `.shp`（单或多个） | `.gdb` / `.gpkg` | GDAL `OpenFileGDB` / `GPKG` 流式写入 |
| `.mdb` | `.gdb` / `.gpkg` / `.shp` | 复用 `MdbEngine`（纯 `pyodbc` + `esri_shape_decoder`）读取，GDAL 写入 |
| `.gdb` / `.gpkg` / `.shp`（单或多个） | `.shp` | GDAL `ESRI Shapefile` 写入（带 `.cpg` 编码声明） |
| `.gdb` / `.gpkg` / `.shp`（单或多个） / `.mdb` | **`.mdb`** | **双引擎自动切换**：优先本机 ArcGIS Desktop 10.x（`arcpy` 子进程），未检测到时自动回退至内置空白 10.x 模板 + `pyodbc` + `esri_shape_encoder` |

### 2.2 输出 `.mdb` 双引擎策略

由于 GDAL 不支持写入 Esri `.mdb`，且 ArcGIS Pro（Python 3）已移除个人地理数据库创建/写入能力，仅 ArcGIS Desktop 10.x（ArcMap 32 位 Python 2.7）支持原生写入 `.mdb`。本设计采用**双引擎自动切换**：

1. **主引擎：`arcpy` 子进程（ArcGIS Desktop 10.x）**
   - 自动探测注册表 `HKLM\SOFTWARE\WOW6432Node\ESRI\Desktop10.*` 及 `C:\Python27\ArcGIS10.*\python.exe`，并允许用户在转换弹窗或配置（`AppSettings.arcgis_python_path`）中手动指定解释器路径。
   - 工作流：先由 64 位主进程将待转换数据（含筛选子集、要素集分组、别名、值域、Z/M、纯属性表）以 **ArcGIS 10.x 兼容 `.gdb`** 格式（`TARGET_ARCGIS_VERSION=ARCGIS_PRO_3_2_OR_LATER` 禁用，使用默认 10.x 兼容格式）写入临时目录，再通过 UTF-8 JSON 参数启动 32 位 `python.exe` 子进程，调用 `arcpy.CreatePersonalGDB_management` 与 `CreateFeatureDataset` / `FeatureClassToFeatureClass` / `TableToTable` / `DomainToTable`（或 `Copy_management`）导入 `.mdb`，保证要素集、字段别名、值域、空间索引与 ArcMap 10.x 元数据完全原生一致。
2. **回退引擎：免 ArcGIS 写入（`assets/template_arcgis10.mdb` + `pyodbc` + `esri_shape_encoder`）**
   - 当本机未检测到 ArcGIS Desktop 10.x（或用户手动强制选择免 ArcGIS 模式）时自动启用，前提为本机已安装 64 位 Microsoft Access ODBC 驱动（复用现有 `odbc_checker.py` 提示与静默安装逻辑）。
   - 复制随程序打包的最小空白 ArcGIS 10.8 模板 `assets/template_arcgis10.mdb`（约 315 KB）至临时路径。
   - 新增纯 Python 编码器 `arclite/core/esri_shape_encoder.py`，将 2D/Z/M ISO WKB 编码为 Esri Shapefile/MDB 二进制 `Shape`（支持 Point、MultiPoint、Polyline、Polygon 及其 Z/M 变体，自动保证外环顺时针、内洞逆时针与准确包络框）。
   - 通过 `pyodbc` 执行 DDL 建表（`OBJECTID COUNTER PRIMARY KEY` + `Shape LONGBINARY` + 用户列 + `Shape_Length` / `Shape_Area`）、批量插入属性与几何，并写入完整的 ArcGIS 10.x 系统元数据表：
     - `GDB_SpatialRefs`（空间参考 WKT 与高精度坐标域参数）
     - `GDB_GeomColumns`（几何列、ShapeType、真实 Extent、SRID、HasZ/HasM）
     - `GDB_Items`（FeatureDataset / FeatureClass / Table / CodedValueDomain / RangeDomain 的 `DE*` XML 定义，包含字段别名、可空性、值域绑定与空间参考）
     - `GDB_ItemRelationships`（`DatasetInFolder`、`DatasetInFeatureDataset`、`DomainInDataset` 关系记录）
   - 写入过程中监测文件大小接近 Access 2 GB 上限（如 > 1.85 GB）时主动报错并中止，防止生成损坏的 `.mdb`。

---

## 3. 严格预检（Preflight）与安全规则

所有转换任务在真正创建或覆盖目标文件之前，统一执行**预检校验**；任一规则不满足时一次性汇总全部问题并抛出 `ValidationError`，绝不静默截断、改名或留下半成品：

1. **目标为 Shapefile（`.shp`）**：
   - 默认字符编码 **`UTF-8`** 并自动写出 `.cpg` 文件（界面可选 `GB18030` 兼容老版本软件）。
   - 按所选编码严格校验每个非系统字段名的字节长度 **≤ 10 字节**，超长则报错列出“图层名.字段名（实际字节数）”。
   - 校验文本字段宽度 **≤ 254**（超限时提示/拦截；注：若为不限宽 `width=0` 仅按实际配置校验，或统一以 SHP 254 上限提示）。
   - 若用户勾选列表中包含**纯属性表**（`GeometryKind.NONE`），直接报错拦截，提示 Shapefile 不支持纯属性表，请取消勾选或改用 GDB/MDB/GPKG。
2. **目标为 `.gdb` / `.mdb`（含多 SHP / 整文件夹合并）**：
   - **仅输出到新建库**：目标路径已存在且未勾选“覆盖”时，直接预检拦截；勾选“覆盖”后先完整写入同目录临时文件/临时目录，全部成功后再原子替换，失败或取消时原目标保持完好。
   - **严格命名校验**：所有待写入的图层名与目标要素数据集名（若有）必须符合合法地理数据库命名规范（字母/下划线/中文开头，仅含字母/数字/下划线/中文，≤ 64 字符，非 SQL/系统保留名），且**不允许重名**（不区分大小写）；多 SHP 合并发现非法文件名或重名时预检直接报错拦截，不静默改名。
   - **要素集 CRS 一致性**：多 SHP 合并并指定目标要素数据集时，所有勾选空间图层必须具有一致的坐标系，否则预检拦截。
3. **取消与清理**：
   - 支持 `CancellationToken` 协作取消与实时进度回调；取消或发生异常时自动清理所有临时 `.gdb`、临时 `.mdb`、临时 `.shp` 及半成品目录。

---

## 4. 模块与文件规划

| 模块路径 | 职责 |
| :--- | :--- |
| `assets/template_arcgis10.mdb` | ArcGIS 10.8 生成的最小空白个人地理数据库模板（315 KB，已随 `ArcLite.spec` 自动打包） |
| `arclite/core/esri_shape_encoder.py` | 纯 Python 2D/Z/M WKB → Esri Shape 二进制编码器（与 `esri_shape_decoder.py` 互逆） |
| `arclite/core/arcgis_locator.py` | ArcGIS Desktop 10.x Python 2.7 环境探测与校验工具 |
| `arclite/core/mdb_writer.py` | 双引擎 `.mdb` 写入器（`arcpy` 10.x 子进程主引擎 + 模板 `pyodbc` 回退引擎） |
| `arclite/core/format_converter.py` | 统一格式转换引擎（预检、单层/整库/多 SHP 源收集、GDB/MDB/SHP/GPKG 路由、原子替换、报告生成） |
| `arclite/core/data_exporter.py` | 扩展 `export_layer_data` 支持 `shp` / `gdb` / `mdb`（复用转换/写入能力，支持 `ALL / FILTERED / SELECTED`） |
| `arclite/utils/settings.py` | 新增 `arcgis_python_path: str = ""` 持久化配置项 |
| `arclite/ui/dialogs/format_convert_dialog.py` | 统一“格式转换”配置弹窗（来源模式切换、图层勾选、目标格式/路径/覆盖、SHP 编码、MDB 引擎状态/路径、要素集） |
| `arclite/ui/dialogs/export_dialog.py` | 补齐 `.shp` / `.gdb` / `.mdb` 导出选项与对应路径选择/覆盖控制 |
| `arclite/ui/catalog_tree.py` & `arclite/ui/main_window.py` & `arclite/ui/layer_tab.py` | 整合顶部“工具 -> 格式转换...”与主工具栏入口、目录树右键整库/单图层“格式转换...”、保留 MDB 表结构“一键转 GDB”快捷方式 |

---

## 5. 验收标准

1. **单元测试与互操作验收**：
   - `esri_shape_encoder` 2D / Z / M 全部几何类型（Point、MultiPoint、Polyline、Polygon 含洞与多部件）经 `decode_esri_shape` 往返无损一致；
   - `mdb_writer` 双引擎（`arcpy` 10.8 与 `pyodbc` 回退引擎）生成的 `.mdb` 均能被 ArcLite 的 `MdbEngine` **以及本机真实 ArcGIS 10.8 `arcpy`** 完整打开并验证要素数、几何、坐标系、要素数据集、字段别名与纯属性表；
   - `format_converter` 完整覆盖 `GDB ↔ MDB ↔ SHP` 全向 6 种组合、多 SHP 合并、严格预检拦截（SHP > 10 字节字段名、纯属性表转 SHP、非法 SHP 文件名、重名冲突、未勾选覆盖）、取消清理、覆盖失败保留原文件；
   - `export_layer_data` 覆盖按 `ALL / FILTERED / SELECTED` 导出 `.shp` / `.gdb` / `.mdb`；
   - UI 测试覆盖 `FormatConvertDialog`、`ExportDialog`、`MainWindow` 与 `CatalogTreeWidget` 全部新入口；
   - 完整 `pytest` 测试套件零失败。
