# ArcLite 坐标系转化（Reprojection）功能设计文档

- **日期**：2026-12-10
- **状态**：已确认并进入实施
- **适用版本**：ArcLite V1.1+

---

## 1. 背景与目标

ArcLite 已具备基于离线 GDAL / PROJ（`PROJ_NETWORK=OFF`）的多格式数据源（`.gdb` / `.mdb` / `.gpkg` / `.shp` / `.geojson`）读取、编辑、表结构维护与导出能力。为满足自然资源、测绘建库场景下日常“单图层改投影”和“整库统一坐标系”的高频需求，新增独立的**坐标系转化（Reprojection）**功能模块。

---

## 2. 核心设计决策

1. **功能范围**：同时支持**单图层重投影**与**整库/多图层批量重投影**，底层共用一套统一的重投影引擎。
2. **输出模式（非破坏性）**：**仅输出为新文件**，绝不写入或改写源库。
   - 单图层输出支持：`.gdb`、`.gpkg`、`.shp`、`.geojson`；
   - 整库批量输出支持：`.gdb`、`.gpkg`。
3. **算法与参数深度**：基于离线 GDAL / PROJ 执行标准坐标重投影，并提供**折叠式高级参数**（三参数 / 七参数 Helmert 转换、自定义中央子午线高斯-克吕格投影生成器）。
4. **目标坐标系选择器**：提供可复用的分层选择器（`CrsPickerDialog`），集成：
   - 国内测绘常用预设（CGCS2000 地理/3度带/6度带、WGS 84、Web Mercator、西安80、北京54）；
   - 持久化最近使用记录（保存在 `settings.json`）；
   - 离线全量 EPSG 模糊搜索（基于 `osr.GetCRSInfoListFromDatabase("EPSG")`）；
   - 按源图层范围智能推荐 CGCS2000 3度带（含带号 / 不含带号）；
   - 导入 `.prj` 文件、从工作区已有图层复制、粘贴 WKT 解析、自定义中央经线高斯投影生成。
5. **边界与容错策略（弹性容错）**：
   - 源坐标系缺失或定义错误时，支持用户**手动指定 / 覆盖源坐标系**；
   - 整库批量转换时，支持配置缺失源 CRS 策略（跳过或使用统一源 CRS），且纯属性表与同 CRS 图层自动无损拷贝；
   - 单图层转换支持 `全部记录` / `当前 SQL 筛选结果` / `当前选中记录`；
   - 个别要素几何重投影失败时跳过并记录到 `ReprojectReport.warnings`，不中断整库任务；用户取消或发生致命错误时自动清理未完成的半成品输出。
6. **UI 入口布局**：采用独立入口，现有 `导出...` 与 `无损升级` 保持精简：
   - 通过 `ToolRegistry` 自动挂载到空间图层标签页工具栏；
   - 左侧目录树右键菜单（空间图层 `坐标系转化...`、数据源 `批量坐标系转化...`）；
   - 主窗口顶部新增 `工具(&T)` 菜单。

---

## 3. 模块架构

```text
arclite/
├── core/
│   ├── crs_catalog.py          # 坐标系预设、离线 EPSG 搜索、PRJ/WKT 解析、自定义高斯投影、智能分带推荐
│   ├── reprojector.py          # DatumTransformParams、PROJ Pipeline 构造、单图层/整库重投影引擎、ReprojectReport
│   ├── mdb_upgrader.py         # 复用 _ogr_geom_type 与 _add_domain_to_gdb
│   └── tool_registry.py        # 挂载单图层工具按钮
├── utils/
│   └── settings.py             # AppSettings 新增 recent_crs 持久化
└── ui/
    ├── theme.py                # 新增 reproject SVG 图标
    ├── catalog_tree.py         # 新增图层/数据源重投影右键菜单与信号
    ├── layer_tab.py            # 支持 ToolSpec 图标渲染
    ├── main_window.py          # 新增“工具(&T)”菜单、ToolRegistry 注册、异步调度与进度弹窗
    └── dialogs/
        ├── crs_picker_dialog.py # 分层坐标系选择弹窗
        └── reproject_dialog.py  # 单图层 / 整库批量坐标系转化配置弹窗
```

---

## 4. 关键技术规范

1. **坐标轴序统一**：所有 `osr.SpatialReference` 实例均强制调用 `SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)`，杜绝 GDAL 3.x 地理坐标系 `(Lat, Lon)` 翻转问题。
2. **七参数 / 三参数 PROJ Pipeline**：
   - 使用 `osr.CoordinateTransformationOptions.SetOperation(pipeline)` 时，配合 `osr.CoordinateTransformation(None, None, opts)` 构造变换器，防止 GDAL 二次轴序翻转；
   - Pipeline 内通过 `+step +proj=push +v_3 ... +step +proj=pop +v_3` 保留原始 Z 高程，实测 `wkbPointZM` 的 Z 与 M 均可完整保留；
   - 支持 `position_vector`（布尔莎位置矢量，默认）与 `coordinate_frame`（坐标框架）两种旋转约定。
3. **多格式兼容**：
   - `.gdb`：保留 `FEATURE_DATASET`、字段别名、值域、Z/M 维度，过滤系统字段；
   - `.gpkg`：保留 Z/M 维度与纯属性表；
   - `.shp`：强制 `ENCODING=UTF-8`，超 10 字节字段名给出截断告警；
   - `.geojson`：目标非 `EPSG:4326` 时传 `RFC7946=NO` 避免隐式二次重投影并附带兼容性提示。

---

## 5. 验证计划

- `tests/test_crs_catalog.py`：预设加载、离线 EPSG 搜索、PRJ/WKT 解析、自定义中央经线生成、智能分带推荐、`recent_crs` 持久化。
- `tests/test_reprojector.py`：多 CRS 往返精度、三/七参数 Helmert 偏移与 ZM 保留、4 种单图层输出格式、筛选/选中范围、坏几何跳过告警、整库保留要素集/纯表/别名/值域、取消后半成品清理。
- `tests/test_reproject_dialogs_ui.py`：`CrsPickerDialog`、`ReprojectDialog`（单图层与整库模式）及 `MainWindow` 菜单与 `ToolRegistry` 挂载冒烟测试。
