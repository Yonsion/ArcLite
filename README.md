# ArcLite — 轻量地理数据台

![Version](https://img.shields.io/badge/version-v1.0.0-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20x64-0078D6)
![Python](https://img.shields.io/badge/python-3.11-3776AB)
![Stack](https://img.shields.io/badge/GUI-PySide6%20%2B%20GDAL%203.13-2EA44F)

**ArcLite** 是一款无需安装 ArcGIS / ArcPy、开箱即用的 Windows x64 轻量级 GIS 数据库浏览与编辑桌面工具（Navicat 风格）。面向自然资源、测绘建库与地理数据处理日常工作，提供秒级启动、多格式打开、图文双向联动、安全事务编辑、可视化表结构维护、坐标系转化（单图层/整库重投影）以及 `.mdb` 无损 Z/M 升级等核心能力。

---

## 核心特性

- **零 ArcGIS 依赖、开箱即用**：内置独立隔离的 GDAL / PROJ 运行环境，不依赖本机 ArcGIS，不污染系统 `PROJ_LIB` / `GDAL_DATA` 环境变量，完全离线解析坐标系（`PROJ_NETWORK=OFF`），支持提供单个独立便携 `.exe` 文件直接运行。
- **多格式统一数据源目录**：支持 `.gdb`（File Geodatabase）、`.mdb`（ArcGIS 9.x / 10.x Personal Geodatabase 与普通 Access 库，兼容解析 `GDB_Items` XML 空间参考与 `GDB_SpatialRefs`）、`.gpkg`（GeoPackage）、`.shp`（Shapefile）、`.geojson`（GeoJSON）。
- **Navicat 风格多标签工作区**：
  - 左侧数据源目录树 + 右侧多图层标签页 + 底部实时运行日志控制台。
  - 每个图层标签页支持 4 种视图模式切换：**图文分屏**、**纯属性表**、**表结构**、**纯图形**。
- **高性能属性浏览与联动筛选**：
  - 虚拟分页属性表，支持超大表流畅滚动浏览、列宽自适应与快捷 **跳转 OID**。
  - 支持标准 **OGRSQL `WHERE`** 条件筛选（带字段快捷插入下拉框）。
  - 地图 **点选 / 框选** 与属性表 **多选** 双向高亮联动，支持 **仅看选中**、**缩放到选中**。
- **60fps 离线矢量渲染引擎**：
  - 基于 `float64` 相对视口坐标变换，彻底避免大坐标（如高斯-克吕格 8 位坐标）渲染抖动。
  - 基于 Shapely `STRtree` 空间索引实现快速点选、框选与要素属性查看弹窗。
  - 支持自定义填充色、边框色、线宽、透明度与字段标注设置。
- **安全事务编辑模式**：
  - 图层默认处于只读保护状态，防止误修改；点击 **开启编辑** 后进入编辑态，支持属性单元格修改暂存、**撤销** 以及显式 **保存修改**。
  - 对 `.mdb` 执行写操作前自动创建轮转备份，降低损坏风险。
- **可视化表结构管理与 Excel 协同**：
  - 支持 **新增字段**、**修改字段**、**批量删除字段**（含全选/取消与系统锁定字段保护）。
  - 新增字段支持 **指定插入位置**（紧跟在指定字段之后），自动适配不同驱动能力。
  - 支持 **导出 Excel 数据字典**、**下载标准建表模板**，以及 **从 Excel 批量建表 / 批量追加字段**。
- **坐标系转化与批量重投影（独立非破坏性输出）**：
  - 支持 **单图层重投影**（导出为 `.gdb` / `.gpkg` / `.shp` / `.geojson`）及 **整库多图层批量重投影**（输出为 `.gdb` / `.gpkg`，保留要素集分组、字段别名、值域、Z/M 维度与纯属性表）。
  - 集成离线全量 **EPSG 模糊搜索**、国内测绘常用预设（CGCS2000 地理/3度带/6度带、WGS 84、Web Mercator、西安80、北京54）、按源范围智能分带推荐、`.prj`/WKT 导入解析、自定义中央子午线高斯投影生成及最近使用记忆。
  - 支持折叠式高级参数：**三参数 / 七参数 Helmert 转换**（`position_vector` / `coordinate_frame` PROJ Pipeline）以及源 CRS 缺失手动指定与容错处理。
- **`.mdb` 无损 Z/M 升级工具**：
  - 内置纯 Python Esri Shape 2D / Z / M 与圆弧（Type 50/51）离散解码器，双代解析 ArcGIS 10.x `GDB_Items` XML 与 9.x `GDB_ObjectClasses` 元数据。
  - 支持将 `.mdb` 一键无损升级为 `.gdb` 或 `.gpkg`，完整保留 Z/M 坐标与字段别名。
- **多格式成果导出**：支持将当前图层或筛选/选中结果导出为 Excel（`.xlsx`）、CSV（`UTF-8-SIG`）、GeoJSON（`EPSG:4326`）或 GeoPackage（`.gpkg`）。
- **现代浅色 / 深色主题**：支持一键切换浅色与深色 UI 主题并持久化保存。
- **一键 Access 驱动引导**：支持同级目录或内嵌 `redist\accessdatabaseengine_X64.exe`（微软官方签名的 64 位 Access Database Engine 2016 安装包）；首次打开 `.mdb` 若本机缺少 64 位 ODBC 驱动，将弹窗引导一键安装。

---

## 格式能力支持矩阵

| 格式 | 读取与渲染 | 属性编辑 | 新增字段 | 修改字段 | 删除字段 | 指定位置插入字段 | SQL 筛选 | Z/M 几何 | 备注 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **FileGDB (`.gdb`)** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 插入指定位置时通过安全临时图层重建并重命名实现 |
| **Personal GDB (`.mdb`)** | ✅ | ✅ | ✅ | ✅ | ✅ | 尾部追加 | ✅ | ✅（读取/升级） | 需本机 64 位 Microsoft Access ODBC 驱动；写前自动轮转备份 |
| **GeoPackage (`.gpkg`)** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 原生支持字段重排（`OLCReorderFields`） |
| **Shapefile (`.shp`)** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 原生支持字段重排；字段名受 DBF 10 字符限制；自动识别 UTF-8/GBK |
| **GeoJSON (`.geojson`)** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 通过原子重写文件方式更新结构与数据 |

---

## 快速开始

### 方式一：下载便携运行包（推荐，免配置）

1. 前往本仓库 [Releases](https://github.com/Yonsion/ArcLite/releases) 页面下载单文件便携版 `ArcLite.exe`（或完整目录包 `ArcLite-v1.0.0-win-x64.zip`）。
2. 双击 `ArcLite.exe` 即可直接运行（无需解压或安装；也可将 `.gdb` / `.gpkg` / `.shp` / `.mdb` 路径作为命令行参数传入直接打开）。
3. **如需读写 `.mdb` 文件**：若系统尚未安装 64 位 Access ODBC 驱动，首次打开 `.mdb` 时软件会自动检测并提示安装；若使用单文件版且需离线引导安装，可在 `ArcLite.exe` 同级目录放置 `redist\accessdatabaseengine_X64.exe`（或使用内嵌驱动构建版本）。

### 方式二：从源码运行（开发环境）

1. 使用 Conda（`conda-forge`）创建隔离环境并安装依赖：

```powershell
conda create -n arclite_build --override-channels -c conda-forge python=3.11 "libblas=*=*openblas" "gdal>=3.8" "shapely>=2.0" "pyodbc>=5.0" pip -y
conda activate arclite_build
python -m pip install "PySide6==6.8.3" "openpyxl>=3.1" "pyinstaller>=6.0" "pytest>=8.0"
```

> **注意**：请勿在 `arclite_build` 环境中安装 Conda 的 `qt6-main` 包，以免与 PySide6 自带的 Qt6 DLL 发生冲突。

2. 启动应用程序：

```powershell
python main.py
```

3. 运行自动化测试套件：

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
pytest tests/ -v
```

---

## 打包发布指南

项目提供了完整的 PyInstaller（支持 `--onefile` 单文件与 `--onedir` 目录模式）与 Inno Setup 打包脚本，详细说明见 [packaging/README.md](packaging/README.md)。

- **构建单文件便携版 (`dist\ArcLite.exe`，推荐)**：采用 OpenBLAS 替代 Intel MKL 并通过 [packaging/pack_filters.py](packaging/pack_filters.py) 自动剔除冗余 Qt 组件及多语言包，生成约 **92 MB** 的单个独立可执行文件，并自动运行 `--self-check` 自检：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -OneFile
```

> 如需将 `redist\accessdatabaseengine_X64.exe` 一并打包进单个 `.exe`，可追加 `-BundleRedist` 参数。

- **构建便携目录 (`dist\ArcLite`)**：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -SkipInstaller
```

- **构建 Windows 安装包 (`release\ArcLite_Setup_v1.0.exe`)**：需本机安装 Inno Setup 6（`iscc` 在 `PATH` 中），然后运行：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

---

## 项目架构与目录说明

```text
ArcLite/
├── main.py                      # 应用入口（含 --self-check 自检与离线 PROJ 环境初始化）
├── rthook_gis.py                # PyInstaller 运行时钩子，隔离 GDAL/PROJ DLL 与数据目录
├── pyproject.toml               # 项目元信息与 pytest 配置
├── assets/                      # 图标与主题 SVG 资源（app.ico, check_light.svg, check_dark.svg）
├── packaging/                   # PyInstaller spec、瘦身过滤器、Inno Setup 脚本与一键构建脚本
│   ├── ArcLite.spec             # 统一支持 --onefile / --onedir 模式的打包配置
│   ├── pack_filters.py          # 冗余 Qt/OpenGL DLL 剔除、翻译精简与 MKL 残留检测
│   ├── environment.yml          # Conda OpenBLAS 瘦身构建环境定义
│   ├── build.ps1                # 一键构建与 --self-check 自检脚本
│   ├── setup.iss                # Inno Setup 6 安装包脚本
│   └── README.md                # 打包详细指南
├── redist/                      # 可选放置微软官方 accessdatabaseengine_X64.exe（不入库）
├── tests/                       # 单元测试与 UI 冒烟测试
└── arclite/
    ├── core/                    # 数据源引擎（OGR / MDB）、Esri Shape 解码、CRS 目录与重投影引擎、Worker 线程、编辑会话、导出与升级
    ├── render/                  # float64 视口变换、Shapely STRtree 空间索引、离屏矢量渲染器
    ├── ui/                      # Navicat 风格主窗口、目录树、虚拟属性表、矢量画布、表结构编辑器、坐标系选择与重投影对话框
    └── utils/                   # 日志系统、应用配置、轮转备份与 64 位 ODBC 检测
```

---

## 常见问题（FAQ）

1. **为什么打开 `.mdb` 提示需要安装 `Microsoft Access Database Engine 2016 Redistributable (64-bit)`？**
   - `.gdb`、`.gpkg`、`.shp`、`.geojson` 均由内置 GDAL 直接读写，无需任何额外驱动；而 `.mdb` 依赖 Windows 64 位 Access ODBC 驱动。
   - 便携版已将微软官方签名安装包置于 `redist\accessdatabaseengine_X64.exe`。若本机装有 32 位 Office 遇到安装提示冲突，可在管理员命令行中使用 `/passive` 或 `/quiet` 参数安装。
2. **为什么 `.gdb` 新增字段并指定插入位置时，提示或耗时略长？**
   - GDAL OpenFileGDB 驱动不支持原地调整已有字段顺序，因此指定中间位置插入时，ArcLite 会在同库内创建结构重排后的临时图层、无损复制要素并原子替换原图层，大表可能需要数秒。
3. **Shapefile 导出或新增字段为什么会被截断？**
   - 这是 Shapefile（`.dbf`）格式本身的规范限制（字段名最多 10 字节）；如需完整长字段名与字段别名，建议使用 `.gdb` 或 `.gpkg`。

---

## 路线图

- **V1.0.0**：完成 `.gdb` / `.mdb` / `.gpkg` / `.shp` / `.geojson` 统一浏览与编辑、图文双向联动、表结构维护与 Excel 批量建表、`.mdb` 无损 Z/M 升级、多格式导出及目录/安装包分发。
- **V1.1（当前最新特性）**：
  - ✅ **坐标系转化与批量重投影**：新增单图层与整库批量坐标系转换引擎、离线 EPSG 模糊检索、智能分带推荐及三/七参数 Helmert 转换支持。
  - ✅ **MDB 空间参考解析增强**：兼容 ArcGIS 10.x `GDB_Items` XML 与不含 `AUTHORITY` 的 Esri WKT，支持自动识别 EPSG 与保留地方独立坐标系。
  - ✅ **单文件便携版（`--onefile`）**：通过 OpenBLAS 与冗余组件裁剪实现约 92 MB 单 `.exe` 零依赖即拷即用。
- **后续规划**：基于 `arclite/core/tool_registry.py` 持续扩展拓扑/几何校验修复、字段批量计算器、属性查重等工具。
