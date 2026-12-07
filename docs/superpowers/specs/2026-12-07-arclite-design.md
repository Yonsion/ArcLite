# ArcLite V1.0 项目需求与架构设计文档

> **项目名称**：ArcLite（轻图 / 轻量地理数据台）  
> **目标平台**：Windows 10 / 11 (x64) 独立桌面应用  
> **状态**：设计文档 v1.0（已通过 Builder Check 审查，待用户审批）  
> **基准日期**：2026-12-07

---

## 1. 项目意图与背景（Intent & Why）

在测绘、国土规划与 GIS 生产工作中，大量成果数据以 Esri `.gdb`（文件地理数据库）和历史遗留 `.mdb`（个人地理数据库）形态存在。现有官方软件存在明显痛点：
- **启动重、依赖许可**：ArcMap / ArcGIS Pro 启动耗时常达 8~15 秒以上，且强依赖高成本商业软件与本机许可，无法在未装 ArcGIS 的办公或质检电脑上运行。
- **格式断层**：ArcGIS Pro（64 位）已彻底放弃对 `.mdb` 的原生支持，而 ArcMap（32 位）早已停更且高分屏体验老旧。
- **高频轻量需求不匹配**：用户 80% 的日常操作其实是“快速打开库 → 看目录树 → 查/改表结构（增删改字段、按 Excel 建字段）→ 查/改属性数据 → 筛选并看图核查 → 导出或把老 `.mdb` 转 `.gdb`”，更接近数据库管理工具（Navicat / DBeaver）而非重型制图软件。

**ArcLite 的核心使命**：打造一款**免安装 ArcGIS、纯开源引擎驱动、秒开、可独立打包分发**的 Windows 桌面端“地信版 Navicat”，让用户在无 ArcGIS 环境下高效完成 `.gdb` / `.mdb`（及常见开源矢量格式）的数据浏览、表结构维护、属性编辑、离线图文联动预览与无损升级。

---

## 2. 目标、非目标与反目标（Goals, Non-Goals, Anti-Goals）

### 2.1 V1.0 核心目标（Goals）
1. **零 ArcGIS 独立运行**：单进程 64 位 Windows 应用，基于 `PySide6 + GDAL OpenFileGDB (>=3.8) + pyodbc + Shapely (>=2.0) + openpyxl`，冷启动 `< 1.5s`；打开 `.gdb`/`.gpkg`/`.shp`/`.geojson` 零外部系统依赖，打开 `.mdb` 仅依赖免费 64 位 Microsoft Access Database Engine ODBC 驱动并内置一键检测与静默安装引导。
2. **多源数据目录树管理**：支持同时挂载多个数据源（拖拽文件/文件夹或菜单打开），按 `数据源 → 要素数据集（Feature Dataset）→ 要素类（点/线/面图标） / 独立表` 清晰展现层级，记录最近打开历史。
3. **完整的表结构维护（Schema Designer）**：
   - 展示字段名、别名（Alias）、逻辑数据类型、长度、精度、小数位、是否可空、是否系统必填、默认值及关联编码值域（Domain）。
   - 支持新增字段、批量删除字段、修改字段（名称/别名/宽度等，按引擎能力自适应），严格保护系统字段并校验字段命名规范与格式约束（如 Shapefile 10 字符限制）。
   - 支持一键导出当前图层表结构为标准 Excel 数据字典、下载建表模板、以及从 Excel 模板预览校验后批量新增字段。
4. **高性能属性表与安全编辑会话**：
   - 采用虚拟化分页与 LRU 页缓存，支持 10 万~50 万行大表秒开与流畅滚动，严禁全量载入 `QTableWidget`。
   - Navicat 风格安全编辑模式（开启编辑 / 脏单元格标色 / 事务保存提交 / 一键放弃撤销），提供针对日期、数值、编码值域（Domain）的单元格专用编辑器与输入校验；支持按引擎能力删除要素/记录行。
   - 顶部快捷 SQL `WHERE` 条件筛选栏，实时同步过滤属性表与矢量画布。
5. **Navicat 风格多图层工作区与 10~50 万级离线高性能矢量画布**：
   - 每个打开的图层独立为一个标签页，页内一键切换 **`图文分屏（默认，表图同屏实时联动）` / `纯属性表` / `表结构设计` / `纯图形`**。
   - 各图层按自身原生坐标系（含 CGCS2000 高斯投影、地方独立坐标系）零失真离线渲染；采用后台异步分批读取 + Shapely 2.x C++ `STRtree` 空间索引 + 离屏 `QPixmap` 视口缓存 + 缩放自适应抽稀。
   - 支持滚轮缩放、拖拽平移、全图、缩放到选中、点选与拉框多选、图文双向高亮定位、单要素几何详情（类型/顶点数/面积/长度/外包框/WKT 摘要）、以及基础配色（填充/边线/透明度/点径）和字段标注切换。
6. **无损升级与多格式导出**：
   - `.mdb` 一键无损升级为 `.gdb`（或 `.gpkg`），完整保留要素数据集分组、空间参考、字段别名与属性几何。
   - 支持将全表 / 当前筛选集 / 当前选中集导出为 `.xlsx`、`.csv`（UTF-8-SIG）、`.geojson`、`.gpkg`。
7. **现代高分屏 UI 与日志可观测性**：
   - 纯 PySide6 原生控件 + 定制现代浅色/深色双主题 QSS + 矢量 SVG 图标。
   - 底部可折叠操作日志面板（记录执行的 OGR / SQL 等效动作、耗时与错误堆栈摘要）+ 状态栏（坐标系名称/EPSG、要素总数/筛选数/选中数、鼠标实时地理坐标、编辑状态）。
8. **完整打包与交付链路**：
   - 交付纯净 Conda 环境配置、`rthook_gis.py`（隔离宿主机 `PROJ_LIB`/`GDAL_DATA` 污染与注册 DLL 目录）、`ArcLite.spec`（PyInstaller `--onedir`）、`odbc_checker.py`、`setup.iss`（Inno Setup）与一键构建脚本。

### 2.2 明确非目标（Non-Goals — 预留扩展点至 V1.1+）
- 交互式空间几何编辑（画布上手绘点线面、节点拖拽编辑、打断/合并图形）
- 多图层共享叠加画布与跨坐标系动态实时重投影（On-the-fly reprojection）
- 在线瓦片底图加载（天地图/OSM 等）与图上测距/测面积工具
- 属性/几何一键质检体检引擎（空值/重复/值域越界/自相交/碎斑/重叠面检测）
- 增强型 Python 字段计算器与双图层表结构 Diff 对比
- 批量坐标系定义/投影转换、`.mdb` 紧缩（Compact）、操作录制转 Python 脚本
- Esri 专属高级对象维护（Topology 规则、Annotation/Dimension 注记类、Geometric Network、Relationship Class、Attribute Rules、Esri 要素子类型 Feature Subtypes）
- 值域（Domain）的新增/编辑管理（V1.0 仅只读展示值域元数据并在属性表提供下拉/范围校验）
- macOS / Linux 平台支持（V1.0 专注 Windows 64 位）

### 2.3 反目标（Anti-Goals — 绝对不可触碰的底线）
- **UI 主线程卡顿**：任何磁盘 I/O、GDAL 查询、ODBC 读写、几何索引或导出操作在主线程同步执行，导致界面冻结 > 200ms。
- **句柄多线程竞争闪退**：跨线程并发调用同一个 GDAL `Dataset` 或 `pyodbc.Connection` 对象导致底层 C++ 崩溃。
- **破坏用户 `.mdb` 库**：允许删除系统表/系统字段、修改空间几何导致索引失配，或在未自动备份且未清理索引的情况下盲目执行 DDL 导致文件损坏。
- **大图内存雪崩**：全量加载十万条属性进内存，或为每个几何要素创建一个 `QGraphicsPathItem`。
- **宿主机环境污染崩溃**：打包成品被目标机已有 ArcGIS / QGIS / PostGIS 的 `PROJ_LIB` 环境变量劫持报错，或因为缺少 64 位 Access 驱动导致无法打开 `.gdb`。

---

## 3. 系统约束与技术指标（Constraints）

| 约束维度 | 明确要求 |
| :--- | :--- |
| **运行平台** | Windows 10 / 11 (x64)，兼容 100%~200% HiDPI 缩放 |
| **运行网络** | 100% 离线运行，强制 `PROJ_NETWORK=OFF`，无外部联网依赖 |
| **构建环境** | 独立 64 位 Conda 环境（Python 3.11）：`conda-forge` 安装 `gdal>=3.8`、`shapely>=2.0`、`pyodbc>=5.0`；`pip` 安装 `PySide6>=6.6`、`openpyxl>=3.1`、`pyinstaller>=6.0`（禁止混装 Conda `qt6-main`） |
| **开源协议** | 仅采用 LGPLv3 / BSD / MIT / X 兼容依赖，禁止引入 GPLv3 强传染 UI 库（如 `PySide6-Fluent-Widgets`） |
| **性能基线** | 冷启动 `< 1.5s`；打开 20 万要素 `.gdb` 图层时，属性表首屏（1000 行）`< 500ms`、画布渐进首帧 `< 1.5s`、全量空间索引 `< 5s`、拖拽/缩放流畅无卡顿、峰值内存 `< 1.2 GB` |
| **安全边界** | MDB 首次写入前必须自动生成备份文件；所有批量编辑提交前必须通过 100% 内存预校验，`.gpkg`/`.mdb` 走真实事务回滚，`.gdb`/`.shp` 走顺序提交并在中途 I/O 失败时精准定位已提交/未提交 OID，`.geojson` 走临时文件重写与原子替换 |

---

## 4. 技术方案比选（Approaches）

针对“免 ArcGIS + 支持 GDB/MDB 及主流矢量格式 + 十万级要素流畅画布”的需求，我们评估了 3 种落地架构：

| 维度 | **方案 A：分层微内核 + pyodbc 自主 MDB 引擎 + 按库串行 Worker + 离屏视口渲染（已选定）** | 方案 B：全 GDAL 读取（含 `PGeo` 读 MDB）+ `pyodbc` 仅写 MDB | 方案 C：本地 SQLite 影子镜像缓存架构 |
| :--- | :--- | :--- | :--- |
| **MDB 读取与元数据** | `pyodbc` 直接解析 `GDB_*` 系统表 + Python `struct` 解码 Esri `Shape` 二进制；单一连接池零锁冲突 | 依赖 GDAL 内置 `PGeo` 驱动读，写时临时切 `pyodbc` 再重载 Dataset | 打开时导入本地 SQLite 临时镜像，保存时回写 |
| **稳定性与打包风险** | **最高**：不依赖 `conda-forge` 中已归为历史维护态的 `PGeo` 插件，规避中文表名乱码与 `.ldb` 双连接抢锁 | 中高风险：`PGeo` 驱动易缺别名/乱码，且与 `pyodbc` 写句柄易冲突 | 需维护双份数据一致性与临时磁盘清理 |
| **大库打开速度** | **秒开**：属性按页懒加载，几何后台渐进索引 | 快，但写后重载全层较慢 | **慢**：GB 级库首次全量灌库耗时数十秒，违背“秒开”目标 |
| **画布渲染性能** | **最优**：自定义 `QWidget` + Shapely `STRtree` + 离屏 `QPixmap` + 局部相对坐标防抖 | 同左（若搭配相同画布） | 同左 |
| **研发成本** | 需自研并充分单测 ~300 行 Esri `Shape` 二进制解码与 MDB 元数据解析器 | 省去二进制几何解码（约少 15% 代码） | 镜像同步与冲突回写代码复杂 |

**选定原因**：用户选择**方案 A**。它以可控的 ~300 行纯 Python 二进制解码器为代价，彻底消除了 GDAL `PGeo` 驱动脆弱性与双连接锁冲突两大生产隐患，同时按库串行 Worker 和离屏视口渲染管线保证了 10~50 万级要素的稳定与流畅。

---

## 5. 总体架构与核心设计契约

### 5.1 系统分层架构

```mermaid
flowchart TB
    subgraph UI["表现层 (PySide6 + 定制 QSS)"]
        MW["MainWindow / ThemeManager / ToolRegistry(V1.1)"]
        CT["CatalogTreeWidget (多库挂载/拖拽)"]
        LT["LayerTabWidget (图层多标签 + 图文分屏/纯表/表结构/纯图)"]
        AT["AttrTableView + VirtualPageModel + Delegates"]
        SE["SchemaEditorView + Excel批量建表弹窗"]
        MC["VectorCanvasWidget (离屏缓存 + 覆盖层 + 双向联动)"]
        LC["LogConsole + StatusBar"]
    end

    subgraph CTRL["调度与服务层 (Core Services)"]
        WM["WorkspaceManager (多库生命周期 & 选区联动)"]
        DW["DataSourceWorker (每库独立串行 QThread 队列 + CancellationToken)"]
        ES["EditSession (脏单元格/删行队列 & 事务提交)"]
        EX["ExcelSchemaService / MdbUpgrader / DataExporter"]
    end

    subgraph RENDER["离线空间渲染层 (Render Engine)"]
        SI["SpatialIndex (Shapely 2.x STRtree + 紧凑几何池)"]
        VP["ViewportTransform (Float64 局部相对坐标 + Y轴翻转 + 抽稀容差)"]
        RN["Tile/Offscreen QPixmap Renderer + Selection/Label Overlay"]
    end

    subgraph ENGINE["统一数据引擎层 (GeoEngine)"]
        EB["BaseGeoEngine & EngineCapabilities"]
        OGR["OgrEngine (.gdb / .gpkg / .shp / .geojson)"]
        MDB["MdbEngine (pyodbc + MdbMetadataParser + EsriShapeDecoder + AutoBackup)"]
    end

    UI --> CTRL
    MC --> RENDER
    RENDER --> DW
    CTRL --> ENGINE
```

### 5.2 工程目录规划

```plaintext
ArcLite/
├── main.py                         # 程序入口（加载 rthook、初始化主题/设置/异常兜底、启动主窗口）
├── rthook_gis.py                   # PyInstaller 运行时钩子（DLL 目录注册 + PROJ/GDAL 环境变量强制隔离）
├── pyproject.toml                  # 项目元数据与 pytest 配置
├── arclite/
│   ├── __init__.py                 # 版本号与应用元信息
│   ├── core/
│   │   ├── models.py               # 领域模型（DataSourceInfo, CatalogNode, LayerInfo, FieldSpec, DomainSpec, FeaturePage, EditBatch, CrsInfo, GeometryInfo, EngineCapabilities）
│   │   ├── errors.py               # 统一异常体系（EngineError, SchemaLockError, ValidationError, DriverMissingError, CancelledError）
│   │   ├── engine_base.py          # BaseGeoEngine 抽象基类（统一目录、表结构、分页数据、几何流、编辑提交、SQL筛选接口）
│   │   ├── engine_ogr.py           # GDAL/OGR 引擎（.gdb OpenFileGDB, .gpkg, .shp, .geojson）
│   │   ├── engine_mdb.py           # pyodbc 自主 MDB 引擎（读写、首次自动 .bak 备份、删列清索引与元数据）
│   │   ├── mdb_metadata.py         # Esri MDB 系统表解析（同时兼容 ArcGIS 10.x GDB_Items XML/关系表 与 9.x GDB_ObjectClasses/FieldInfo）
│   │   ├── esri_shape_decoder.py   # Esri Shapefile 二进制 Shape 解码器（直接产出完整 2D/Z/M ISO WKB；Type 50/51 曲线高精度弦高离散化）
│   │   ├── datasource_worker.py    # 单数据源串行任务线程（优先级队列 + 进度信号 + CancellationToken）
│   │   ├── workspace_manager.py    # 多数据源挂载、关闭清理、跨视图选区与刷新协调
│   │   ├── edit_session.py         # 属性安全编辑会话（脏单元格跟踪、类型/值域校验、撤销与批量提交载荷构建）
│   │   ├── validator.py            # 字段名规范校验（保留字、字符集、Shapefile 10字节限制、重名检测）
│   │   ├── excel_schema.py         # Excel 数据字典导出、模板生成与模板解析校验
│   │   ├── mdb_upgrader.py         # MDB -> GDB / GPKG 流式无损升级服务
│   │   ├── data_exporter.py        # 全量/筛选/选中记录导出（XLSX / CSV / GeoJSON / GPKG）
│   │   └── tool_registry.py        # V1.1 扩展工具注册接口（预留质检、字段计算器、结构 Diff 挂载点）
│   ├── render/
│   │   ├── viewport.py             # 世界坐标<->屏幕坐标 Float64 局部相对变换、Y轴翻转、范围计算与抽稀容差
│   │   ├── spatial_index.py        # 基于 Shapely 2.x STRtree 的要素空间索引、命中查询、框选查询与内存池
│   │   └── renderer.py             # 离屏 QPixmap 主图层渲染、自适应简化、高亮叠加与防重叠简易标注
│   ├── ui/
│   │   ├── theme.py                # 浅色/深色现代 QSS 主题与内联 SVG 矢量图标工厂
│   │   ├── main_window.py          # 主窗口（菜单栏、主工具栏、左侧目录停靠、中央多标签、底部日志控制台、状态栏）
│   │   ├── catalog_tree.py         # 多库目录树（支持拖拽打开、右键菜单：打开/转GDB/导出字典/刷新/移除）
│   │   ├── layer_tab.py            # 单图层工作标签页（视图模式切换、SQL 筛选栏、安全编辑工具条、图文分屏器）
│   │   ├── attr_table_model.py     # 基于 FID 列表 + LRU 页缓存的虚拟 QAbstractTableModel
│   │   ├── attr_table_view.py      # 属性表视图（右键定位到图、复制值、仅看选中、跳转行/OID）
│   │   ├── cell_delegates.py       # 单元格类型/日期/数值/编码值域下拉编辑器与 NULL 快捷处理
│   │   ├── schema_editor_view.py   # 表结构视图（字段表格、新增/修改/批量删字段、导出字典、Excel 批量建字段）
│   │   ├── map_canvas.py           # VectorCanvasWidget（60fps 离屏缓存平移缩放、防抖重绘、点选/框选、悬浮坐标）
│   │   ├── log_console.py          # 底部可折叠日志面板（级别过滤、耗时显示、清空/复制）
│   │   └── dialogs/
│   │       ├── field_dialog.py     # 新增/修改字段表单弹窗（实时合法性校验）
│   │       ├── excel_import_dialog.py # Excel 批量建字段预览与校验弹窗
│   │       ├── upgrade_dialog.py   # MDB -> GDB/GPKG 一键无损升级弹窗
│   │       ├── export_dialog.py    # 多格式数据导出配置弹窗
│   │       ├── feature_info_dialog.py # 单要素几何详情与属性摘要面板/弹窗
│   │       └── style_label_dialog.py  # 图层简单配色（填充/边线/透明度/点径）与标注字段设置弹窗
│   └── utils/
│       ├── odbc_checker.py         # 64位 Access ODBC 驱动检测与 /quiet UAC 静默安装引导
│       ├── backup.py               # MDB 首次修改自动备份管理（<name>.mdb.bak，防覆盖策略）
│       ├── settings.py             # QSettings / JSON 用户配置持久化（主题、最近文件、分页大小、窗口布局）
│       └── logger.py               # 统一日志桥接（文件日志 + 线程安全推送至底部 LogConsole）
├── assets/
│   └── app.ico                     # 应用图标
├── packaging/
│   ├── environment.yml             # 纯净 Conda 环境定义（conda-forge + pip 分离安装说明）
│   ├── ArcLite.spec                # PyInstaller --onedir 打包配置（收集 DLL/PROJ/GDAL 并裁剪重型 Qt 模块）
│   ├── setup.iss                   # Inno Setup 安装包脚本（含 64 位注册表检测与静默安装 ACE 驱动）
│   └── build.ps1                   # Windows 一键构建与产物自检脚本
└── tests/
    ├── conftest.py                 # 动态构造真实 .gdb/.gpkg/.shp/.geojson 测试夹具（GDAL 生成）
    ├── test_engine_ogr.py          # OGR 引擎读写、OGR字段子类型(OFSTInt16/Float32)、别名、值域、SQL筛选、提交/GeoJSON原子重写测试
    ├── test_esri_shape_decoder.py  # 点/线/面/多点/带洞面/Z/M完整WKB输出与Type 50/51曲线离散化解码测试
    ├── test_engine_mdb.py          # MDB 10.x(GDB_Items XML)与9.x双代元数据解析、安全写入、备份、删列清索引测试（含 mock/条件实测）
    ├── test_edit_session.py        # 脏队列、撤销、校验、批量提交测试
    ├── test_excel_schema.py        # Excel 数据字典导出与模板导入校验测试
    ├── test_exporter_upgrader.py   # MDB->GDB 升级与 XLSX/CSV/GeoJSON/GPKG 导出测试
    ├── test_render_pipeline.py     # 视口坐标变换、大坐标防抖、STRtree 查询、抽稀与渲染测试
    └── test_ui_smoke.py            # PySide6 界面关键交互与虚拟表模型冒烟测试（offscreen 模式）
```

### 5.3 数据引擎能力矩阵（`EngineCapabilities`）

UI 按钮状态（启用/禁用/提示文案）全部由当前图层的 `EngineCapabilities` 驱动，禁止在 UI 层硬编码格式判断：

| 能力项 | `.gdb` (OpenFileGDB) | `.mdb` (pyodbc) | `.gpkg` (OGR) | `.shp` (OGR) | `.geojson` (OGR) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| 要素数据集分组 | ✅ | ✅ (`GDB_Items` XML / `GDB_FeatureDataset`) | ❌（扁平） | ❌（单图层） | ❌（单图层） |
| 独立纯属性表 | ✅ | ✅ | ✅ | ❌ | ❌ |
| 字段别名（Alias）读取 | ✅ | ✅ (`GDB_Items` XML / `GDB_FieldInfo`) | ✅ | ❌ | ❌ |
| 编码/范围值域（Domain）读取 | ✅ | ✅ (`GDB_Items` XML / `GDB_Domains`，只读) | ❌ | ❌ | ❌ |
| 属性单元格编辑 | ✅（顺序提交） | ✅（事务回滚 + 首次 `.bak`） | ✅（事务回滚） | ✅（顺序提交） | ✅（原子重写，>50MB提示） |
| 删除记录行 / 要素 | ✅（顺序提交） | ❌（锁定，防坏空间索引） | ✅（事务回滚） | ✅（删后自动 `REPACK`） | ✅（原子重写） |
| 新增普通字段 | ✅ | ✅（Access SQL DDL，物理列） | ✅ | ✅（限 ≤10 字节） | ✅（原子重写） |
| 批量删除用户字段 | ✅ | ✅（先清索引与 9.x 元数据） | ✅ | ✅ | ✅（原子重写） |
| 修改字段（改名/别名/宽度） | ✅ (`AlterFieldDefn`) | ❌（引导转 `.gdb`） | ✅（视 SQLite 能力） | ⚠️ 仅改名/宽度 | ✅（改名，原子重写） |
| 空间几何编辑 | ❌（V1.0 均只读） | ❌（锁定，引导转 `.gdb`） | ❌ | ❌ | ❌ |
| 真实数据库事务回滚 | ❌（全量预校验+失败精确报告） | ✅（ODBC 事务） | ✅（SQLite 事务） | ❌（全量预校验+失败精确报告） | ✅（临时文件原子替换） |
| SQL `WHERE` 筛选方言 | `OGRSQL` | `Access SQL` | `SQLite / OGRSQL` | `OGRSQL` | `OGRSQL` |
| 一键无损转 `.gdb` / `.gpkg` | ✅ | ✅（核心刚需） | ✅ | ✅ | ✅ |

### 5.4 逻辑字段类型跨格式映射规范

为了避免跨格式创建字段或导入 Excel 模板时丢失精度或类型错乱，统一定义 `LogicalFieldType`：

| 逻辑类型 (`LogicalFieldType`) | Excel 模板别名 | GDAL OGR (`OFT` + `OFST`) | Access SQL DDL (`.mdb`) | 长度 / 精度规则 |
| :--- | :--- | :--- | :--- | :--- |
| `SHORT` | `Short` / `短整型` | `OFTInteger` + `OFSTInt16` | `SHORT` | 忽略长度 |
| `LONG` | `Long` / `长整型` | `OFTInteger` + `OFSTNone` | `LONG` | 忽略长度 |
| `BIGINT` | `BigInt` / `64位整型` | `OFTInteger64` | `DOUBLE`（提示降级） | 忽略长度 |
| `FLOAT` | `Float` / `单精度` | `OFTReal` + `OFSTFloat32` | `SINGLE` | 忽略长度 |
| `DOUBLE` | `Double` / `双精度` | `OFTReal` + `OFSTNone` | `DOUBLE` | 可选精度/小数位 |
| `TEXT` | `Text` / `文本` | `OFTString` | `TEXT(n)`（`n>255` 转 `MEMO`） | 默认 50，最大 65535（SHP 上限 254） |
| `DATE` | `Date` / `日期` | `OFTDate` | `DATETIME` | 忽略长度 |
| `DATETIME` | `DateTime` / `日期时间` | `OFTDateTime` | `DATETIME` | 忽略长度 |
| `BLOB` | `Blob` / `二进制` | `OFTBinary`（界面只读显示 `<BLOB>`） | `LONGBINARY`（只读） | 只读不可编辑 |
| `GUID` | `GUID` | `OFTString` + `OFSTUUID` | `TEXT(38)` | 固定 38 |

**系统字段保护规则（严禁删除与编辑）**：
- 任何带有 `is_system=True` 或名称（忽略大小写）命中 `OBJECTID`、`FID`、`OID`、`SHAPE`、`GEOM`、`GEOMETRY`、`SHAPE_LENGTH`、`SHAPE_AREA`、`GLOBALID` 的字段，表结构界面置灰锁定且不可勾选删除，属性表单元格设为只读。
- 在 `.mdb` 中自动隐藏所有以 `GDB_`、`MSys` 开头的系统表以及 `*_Shape_Index` 空间索引表。

### 5.5 `MdbEngine` 核心细节与安全机制

1. **双代 Esri 元数据解析 (`mdb_metadata.py`)**：
   - 自动探测表结构并按优先级兼容三类 `.mdb`：
     - **ArcGIS 10.x 个人地理数据库（主流）**：检测到 `GDB_Items` 与 `GDB_ItemRelationships` 时，解析 `GDB_Items.Definition` XML 提取要素数据集、要素类/独立表层级关系、字段别名（`AliasName`）、可空/默认值，以及编码/范围值域（`CodedValueDomain` / `RangeDomain`）；同时联合 `GDB_GeomColumns` 与 `GDB_SpatialRefs` 提取几何列名、外包框、几何维度（2D/Z/M）与空间参考 WKT/EPSG。
     - **ArcGIS 9.x 个人地理数据库（历史兼容）**：检测到 `GDB_ObjectClasses`（无 `GDB_Items`）时，联合 `GDB_FeatureDataset`、`GDB_GeomColumns`、`GDB_SpatialRefs`、`GDB_FieldInfo` 与 `GDB_Domains` 还原目录树、别名、值域与空间参考。
     - **普通 Access `.mdb` 降级模式**：两者均不存在时，通过 `pyodbc` 列举全部非 `MSys*` 用户表，按独立纯属性表浏览。
2. **Esri `Shape` 二进制解码与 2D/Z/M 无损 WKB 输出 (`esri_shape_decoder.py`)**：
   - 解码器直接输出 **标准 ISO WKB（含完整 2D / Z / M 维度）**，从而在 `MDB -> GDB/GPKG` 升级时彻底旁路 Shapely（避免 Shapely 丢弃 M 值），100% 保留测绘 3D 高程（Z）与里程（M）；而 2D 矢量画布加载时从同一解码器或 WKB 取 XY 构建 2D Shapely 几何用于 `STRtree` 索引与渲染：
     - `0` Null、`1` Point、`3` PolyLine、`5` Polygon（根据环绕方向自动区分外环顺时针与内孔逆时针，输出合法 `Polygon` / `MultiPolygon` WKB）、`8` MultiPoint；
     - `11/13/15/18`（Z+可选 M 变体：PointZ/PolyLineZ/PolygonZ/MultiPointZ）与 `21/23/25/28`（M 变体）：完整解析 Z 数组与可选 M 数组（兼容 Esri `no-data` M 阈值 `<-1e38`），输出对应 ISO WKB `PointZ/LineStringZ/PolygonZ/PointM/.../PointZM`；
     - `50/51/53`（Esri General Extended 类型，含标志位与圆弧/贝塞尔修饰段）：保留基础顶点与 Z/M，并对圆弧修饰段按高精度弦高容差（默认角步长 1°）离散化为折线段，同时返回 `had_linearized_curves=True` 标志供升级报告与日志汇总提示，绝不抛未捕获异常阻塞加载。
3. **MDB 首次写入自动备份与删列清索引（物理列安全边界）**：
   - 在同一挂载会话中，对某个 `.mdb` 执行**首次**写入（属性 `UPDATE` 或字段 `ALTER TABLE`）之前，`BackupManager` 自动将其完整复制到同目录 `<stem>.mdb.bak`（若已存在则追加时间戳 `<stem>_YYYYMMDD_HHMMSS.mdb.bak`），并在状态栏与日志输出备份路径；备份失败则中止写入。
   - **物理列边界（工程决策）**：在 `.mdb` 中新增/删除字段仅安全操作物理 Access 列与索引（9.x 删列时顺带清理 `GDB_FieldInfo` 孤儿行），**不直接篡改 ArcGIS 10.x `GDB_Items` 私有 XML**（避免损坏 ArcMap 内部对象模型）；因此在 `.mdb` 新增字段时，UI 禁用“别名/值域绑定”输入并给出明确提示：“MDB 仅支持增删普通物理列，如需维护字段别名/值域或重构，请使用一键无损升级 `.gdb`”。
   - 删除字段时，先查询 `cursor.statistics(table_name)` 找出引用该列的索引并执行 `DROP INDEX [idx] ON [table]`，再执行 `ALTER TABLE [table] DROP COLUMN [col]`。
   - 当用户尝试执行 MDB 不支持的操作（如改字段名/别名、删要素行、改几何）时，给出明确提示并提供一键跳转 **“无损升级为 `.gdb`”** 对话框。

### 5.6 并发安全模型（Per-Datasource Serialized Worker）

- **硬约束**：GDAL `Dataset` 与 `pyodbc.Connection` 均非线程安全。
- **设计方案**：
  - 每个打开的数据源由 `WorkspaceManager` 分配一个专属 `DataSourceWorker(QThread)` 实例，该数据源的引擎实例**只在所属 Worker 线程内创建、访问和销毁**。
  - 任务队列支持两级优先级：
    - **高优先级（交互类）**：目录列举、表结构读取、属性表分页拉取、单要素几何详情、SQL 计数、编辑提交、字段增删改；
    - **低优先级（流式后台类）**：全图层几何分批读取建索引、数据导出、MDB→GDB 升级；低优先级任务每处理一批（如 2000 要素）让出一次队列检查，确保点击表格分页或取消按钮时可在 `< 100ms` 内响应。
  - **状态互斥**：执行表结构变更（增/删/改字段）前，若该图层 `EditSession` 存在未提交脏单元格，弹窗提示用户先“保存”或“放弃”属性编辑；执行期间该图层 UI 展示轻量遮罩/忙碌状态。

### 5.7 属性表虚拟分页、安全编辑与 SQL 筛选

- **无感虚拟滚动模型 (`VirtualPageTableModel`)**：
  - 打开图层或应用 SQL 筛选后，Worker 线程执行一次轻量查询获取有序 `fid_list`（例如 `SELECT OBJECTID` 或 OGR 只读 FID，20 万整数在 Python/array 中仅占 ~1.6MB 内存）。
  - `QTableView` 根据 `len(fid_list)` 设置总行数；可见区域请求某行时，模型定位所属页（每页默认 `1000` 行，LRU 缓存最近 `10` 页），若未命中则先返回占位符 `...` 并向 Worker 提交高优分页读取任务，返回后局部发出 `dataChanged` 刷新可见区。
  - 支持工具栏输入 OID 或行号快速跳转，支持“仅显示选中行”过滤开关。
- **安全编辑会话与分引擎提交策略 (`EditSession`)**：
  - 默认处于**只读浏览态**，防止误触改脏生产数据；点击工具栏 **“开启编辑”** 后允许双击单元格修改。
  - 脏单元格在表格中以醒目浅琥珀色底纹标出，状态栏实时显示 `未保存修改: N 项`；点击 **“撤销全部”** 立即清空脏队列恢复原值。
  - **提交前 100% 内存预校验**：点击 **“保存”** 时，先在内存中对全部脏单元格执行类型转换、长度上限、可空性与 Domain 范围/编码校验；任一不合规直接拦截并定位首个非法单元格，不触发任何磁盘写入。
  - **按驱动特性的提交策略**：
    - **`.gpkg` 与 `.mdb`**：开启原生数据库事务（SQLite / ODBC `autocommit=False`），任一 SQL/写失败全量 `ROLLBACK`。
    - **`.gdb` 与 `.shp`**：按 OID 顺序执行 `SetFeature` / `DeleteFeature`（`.shp` 含删行时末尾自动执行 `REPACK` 清理 `.dbf` 墓碑记录）；若中途突发磁盘/权限 I/O 异常，立即中止剩余写入，向用户精准报告 `已提交 OID 列表` 与 `首个失败 OID 及错误详情`，仅清除已成功项并保留失败项在脏队列中。
    - **`.geojson`**：因 GDAL `GeoJSON` 驱动不支持原地修改，保存属性变更或增删字段时通过同目录临时文件完整重写后执行原子 `os.replace()` 替换并自动刷新图层 FID 索引（若文件体积 `> 50 MB`，在进入编辑/保存前弹窗提示重写耗时）。
- **SQL 筛选栏**：
  - 提供单行 SQL `WHERE` 输入框 + 字段名快速双击插入下拉 + 常用运算符提示 + “应用 / 清除”按钮；保留最近 10 条历史筛选表达式。
  - 筛选生效时，属性表与矢量画布同步使用同一过滤集合（画布仅绘制匹配要素并自动提示可“缩放到筛选结果”）。
  - 对 OGR 数据源设置 `layer.SetAttributeFilter(where_sql)`；对 MDB 数据源执行参数/转义校验后的 `WHERE` 子句（仅允许单条过滤条件，拦截分号与 `DROP/DELETE/UPDATE/INSERT/ALTER` 等非查询关键字，防误操作）。

### 5.8 离线高性能矢量画布与图文双向联动

1. **大坐标防抖动变换 (`ViewportTransform`)**：
   - 测绘数据（如 CGCS2000 3 度带高斯投影 `X ≈ 38,500,000, Y ≈ 3,400,000`）若直接将 `float64` 坐标转成 Qt `QPointF`（或经由矩阵放大），容易产生浮点精度锯齿。
   - **硬性实现规则**：所有世界坐标均以 `float64` 存储；绘制前统一减去当前视口中心 `(center_x, center_y)`，按当前比例尺缩放并翻转 Y 轴后直接生成屏幕像素坐标再构建 `QPainterPath`，彻底消除大坐标抖动。
2. **渲染管线与 60fps 交互**：
   - **后台建索引**：打开含几何图层后，低优先级任务分批（每批 2000 要素）读取 `(fid, shapely_geom)`，每批同步构建增量视图触发画布渐进刷新，全部完成后构建完整 Shapely 2.x `STRtree` 空间索引（期间顶部显示细进度条与“取消”按钮）。
   - **视口裁剪与自适应简化**：重绘时先用当前视口世界矩形查 `STRtree`（叠加 SQL 筛选集合），仅处理可见要素；若要素外包框 `< 1.5px` 直接以点/1px 矩形极速绘制；折线与多边形按 `tolerance = units_per_pixel * 0.75` 执行 `geom.simplify(tolerance, preserve_topology=False)` 后绘制至离屏 `QPixmap`。
   - **丝滑交互**：鼠标拖拽平移或滚轮缩放时，主线程直接以硬件加速仿射变换重绘上一帧 `QPixmap`（60fps 零卡顿），停手 `60ms` 防抖后异步触发高清重绘并替换缓存帧。
   - **独立覆盖层**：高亮选中要素（亮青/橙色描边与半透明填充）、拉框选区虚线框、以及可选字段标注（带简易外包框碰撞跳过，避免标注糊成一团）直接绘制在缓存帧之上，选中反馈 `< 30ms`。
3. **图文双向联动**：
   - **表 → 图**：单击属性表行 → 立即高亮画布对应要素；双击行或点击“缩放到选中” → 画布平滑定位到该要素外包框（四周留 15% 边距；点要素按图层对角线 2% 或合理默认跨度定位）并触发 300ms 高亮脉冲。
   - **图 → 表**：画布点选（命中容差 5px，按点→线→面优先级取最近命中）或拖拽拉框多选（支持 `Ctrl` 增量选择）→ 同步更新共享 `SelectionModel`，属性表自动滚动至首个选中 OID 行并高亮，用户可勾选“仅看选中”聚焦查看。
   - **单要素详情**：右键画布选中要素或点击“要素详情”按钮，弹出面板展示几何类型、部件数/顶点数、计算面积与周长/长度（标明原生坐标系单位）、外包框范围、WKT 摘要及全部属性键值。
   - **基础配色与标注**：画布工具栏提供快捷面板，可自定义当前图层填充色、边线色、线宽、透明度、点大小，并可下拉选择任一属性字段开启/关闭图面文字标注。

### 5.9 Excel 表结构模板、MDB→GDB 升级与数据导出

- **Excel 字典与模板 (`excel_schema.py`，基于 `openpyxl`)**：
  - 导出字典生成 `.xlsx`，固定列：`字段名 | 别名 | 类型 | 长度 | 精度 | 可空 | 默认值 | 说明`（首行冻结加粗，附带第 2 个 Sheet“填写规范”说明合法类型枚举）。
  - 从 Excel 批量建字段：导入后先展示预览校验表格，逐行标示状态（`✅ 可新增` / `⚠️ 已存在将跳过` / `❌ 命名非法或超出格式上限`），用户确认后仅对通过校验的字段批量调用引擎 `add_fields`。
- **MDB → GDB / GPKG 一键无损升级 (`mdb_upgrader.py`)**：
  - 用户选择输出 `.gdb` 路径（新建或覆盖确认）及待迁移图层清单（默认全选）；后台按原 `Feature Dataset` 分组创建对应图层（匹配目标 2D/Z/M 几何类型，如 `wkbPolygon25D` / `wkbPolygonZM`），写入完整 `SpatialReference`（WKT/EPSG）、字段定义与别名，并**尽力将解析到的编码/范围值域（Coded/Range Domain）迁移为目标 `.gdb` 的 `OGRFieldDomain`**（遇到不支持的值域类型在结束报告中汇总提示）。
  - 流式迁移属性与几何：使用 `esri_shape_decoder` 直接输出完整 2D/Z/M 标准 WKB 经 `ogr.CreateGeometryFromWkb` 写入目标库（旁路 Shapely 避免丢失 M 值，彻底绕开 GDAL `PGeo` 依赖）；若存在 Type 50/51 曲线离散化则在最终迁移摘要报告中明确列出对应图层与条数。完成后一键挂载打开新 `.gdb`。
- **多格式导出 (`data_exporter.py`)**：
  - 范围可选：`全部记录` / `当前 SQL 筛选结果` / `当前选中记录`。
  - 支持：`.xlsx`（纯属性 + 可选附加几何面积/长度/WKT 列，超 104 万行自动提示改用 CSV）、`.csv`（`utf-8-sig` 避免 Excel 打开中文乱码）、`.geojson`（自动检测坐标系，非 WGS84 时使用 `osr.CoordinateTransformation` 转至 EPSG:4326；若原图层缺失坐标系则提示并允许原样导出或取消）、`.gpkg`（保留原坐标系与几何）。

### 5.10 打包与部署体系（Turn 3 落地规范）

- **环境构建 (`packaging/environment.yml` + `packaging/build.ps1`)**：
  - 创建隔离 64 位 Conda 环境 `arclite_build`（Python 3.11），先 `conda install -c conda-forge "gdal>=3.8" "shapely>=2.0" "pyodbc>=5.0"`，再 `pip install PySide6 openpyxl pyinstaller pytest`。
- **运行时环境隔离 (`rthook_gis.py`)**：
  - 在 `getattr(sys, "frozen", False)` 模式下，通过 `os.add_dll_directory(os.path.join(sys._MEIPASS, "gdal_dlls"))` 注册动态库，并强制覆写 `PROJ_DATA`、`PROJ_LIB`、`GDAL_DATA`、`GDAL_DRIVER_PATH` 与 `PROJ_NETWORK=OFF`，杜绝宿主机旧环境变量劫持。
- **PyInstaller 配置 (`packaging/ArcLite.spec`)**：
  - 采用 `--onedir` 目录模式（关闭 `upx` 避免 Qt/GDAL DLL 崩溃或杀软误报），动态收集 `$CONDA_PREFIX/Library/bin/*.dll` 至 `gdal_dlls/`、`share/proj` 至 `proj_data/`、`share/gdal` 至 `gdal_data/`、`lib/gdalplugins` 至 `gdal_plugins/`；排除 `QtWebEngine*`、`Qt3D*`、`QtMultimedia*`、`QtQuick*`、`QtQml*`、`tkinter`、`matplotlib` 显著瘦身。
- **Access ODBC 驱动按需检测 (`arclite/utils/odbc_checker.py`)**：
  - 仅在打开 `.mdb` 时调用 `pyodbc.drivers()` 检测 64 位 `Microsoft Access Driver (*.mdb, *.accdb)`；缺失时提示不影响 `.gdb` 使用，若安装包同级 `redist/accessdatabaseengine_X64.exe` 存在则通过 PowerShell UAC 提权以 `/quiet` 参数一键静默安装（绕过 32 位 Office 位数冲突），否则给出微软官方下载地址指引。
- **Inno Setup 脚本 (`packaging/setup.iss`)**：
  - 打包 `dist/ArcLite/*` 及可选 `redist/accessdatabaseengine_X64.exe`，通过 `HKLM64\SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers` 仅在缺失时静默安装驱动，生成 `ArcLite_Setup_v1.0.exe`。

---

## 6. 交由实现阶段自主决定的细节（What's Left to the Builder）

以下实现级细节不改变产品行为，交由后续实施计划与开发阶段直接拍板落地：
- QSS 浅色/深色主题的具体色板数值、圆角与间距、内置 SVG 图标路径设计；
- 页缓存具体淘汰实现细节、防抖精确毫秒值（推荐 50~80ms）及渐进加载每批要素条数微调（推荐 2000~5000）；
- Shapefile 无 `.cpg` 文件时的默认中文编码回退检测策略（优先 `UTF-8` 试解失败后回退 `GB18030`）；
- 日志文件本地轮转大小、保留份数及底部控制台最大展示行数（推荐 2000 行环形缓冲）；
- 单元测试中合成 `.gdb`/`.gpkg`/`.shp` 与模拟 `.mdb` 测试夹具的具体构造方式。
