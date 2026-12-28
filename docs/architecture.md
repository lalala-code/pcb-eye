# `pcb-eye` 技术架构与 6 周冲刺方案

本文档承接项目立项讨论，完整沉淀 **`pcb-eye`（`lceda-spatial-eye`）** 的四层架构、核心算法边界、安全写回护栏与 6 周里程碑排期（紧扣 **2027-02-12** 提交截止日）。

---

## 一、设计原则

1. **零模型训练、模型无关**：不训练 YOLO/ViT，不依赖本地 GPU 或大权重文件；将精确几何问题交给确定性算法，将工程上下文研判交给任意现成多模态大模型（VLM）。
2. **CLI 与 MCP 同核双端**：所有能力沉淀在 `src/pcb_eye/` 核心引擎中，CLI（人类/脚本/CI）与 MCP Server（Claude Code / Cursor / QwenCode 等 Agent）共享同一套实现。
3. **写回必须带安全护栏**：任何涉及修改 `.eprj3` 的操作必须满足 `Dry-Run 预览` → `人工确认` → `自动快照备份` → `官方校验脚本 validate-source.js 验证` → `失败自动回滚` → `lceda-pro DRC 复验`。

---

## 二、模块详细设计

### 模块 1：`.eprj3` 解析与统一空间中间层（Spatial IR）

#### 1.1 官方数据格式要点（已按 `easyeda/easyeda-format-skill` 源码核实）
- `.eprj3` 是嘉立创EDA专业版 V4 的文件夹化工程格式：
  ```text
  MyProject/
  ├── MyProject.eprj3            # 工程索引与全局元数据（单个 JSON 清单，非记录流）
  ├── sch/<schematic>/           # 原理图目录 (*.esch2 / *.ecfg / *.evar)
  ├── pcb/<pcb title>.epcb2      # PCB 源文件（DOCHEAD 多段记录流）
  └── panel/<panel title>.epan2  # 拼板文件
  ```
- `.epcb2` 为基于最终一致性的多段 `DOCHEAD` 日志流：
  - 首行 `{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","client":"<16hex>","uuid":"<16hex>",...}|`（`DOCHEAD` 无 `id`），后续可内嵌 `FOOTPRINT` / `FONT` / `BLOB` 文档段。
  - 普通图元行：`{"type":"<TYPE>","ticket":<int>,"id":"<id>"}||{<payload>}|`，行分隔符恒为 **`|\n`（LF，非 CRLF；最后一行末尾无 `|`）**。
  - **冲突判优规则**：文档内以归一化 `id` 为键（`type` 不参与判优）；`ticket` 大者胜，同 `ticket` 时 `client` 字典序大者胜。
  - **删除规则**：删除单个原子通过写空载荷 `{"type":"…","id":"…","ticket":N}||` 表达；删除整个文档段使用 `{"type":"DELETE_DOC","ticket":N}||{"isDelete":true}`。
  - **单位规范**：PCB 坐标与尺寸严格以 **mil** 为单位（`1 mil = 0.0254 mm`）；对外输出与渲染刻度统一换算为 **mm**，写回时保留高精度 `mil` 原值。

#### 1.2 核心处理步骤与已核实的关键图元语义
1. **多段日志流状态机回放**：按 `DOCHEAD` 切分文档段（分离 `PCB` 与内嵌 `FOOTPRINT` / `FONT`），按官方 `(ticket, client)` 规则去重与处理空载荷删除，完整支持 `ELayerCode` 官方层号映射（`1=Top`, `2=Bottom`, `3=TopSilk`, `4=BottomSilk`, `11=Outline`, `12=Multi`, `15..46=Inner1..32` 等）。
2. **几何标准化（转为 Shapely 对象）**（坐标与镜像规则已在 3 份真实 `.epcb2` 上按走线端点 `0.00 mil` 误差实测验证）：
   - **坐标系与板框**：PCB 坐标系 **+Y 向上**；矩形路径 `["R", x, y, w, h, rot, cornerRadius]` 中 `(x, y)` 为**左上角**，因此 Y 范围为 `[y - h, y]`。实测真实板框除 `BOARD` 单例外，更常见于 `layerId=11`（`Outline`）上的 `POLY`（`polyType` 可为 `"BOARD_OUTLINE"` 或 `"NORMAL"`）。
   - `LINE` / `ARC` / `POLY` → `LineString.buffer(width / 2)`（自动过滤端点距离 `< 0.1 mil` 或 `width <= 0` 的退化线段，以及 `angle` 接近 `0/±360` 的退化 `ARC`）。
   - `PAD`（`ELLIPSE`/`RECT`/`OVAL`/`POLYGON` + `hole`）& `VIA` → 精确 `Polygon`；元件引脚网络映射由键式 id `["PAD_NET", componentId, padNum, padLocalId]` 的 `PAD_NET` 关联。
   - **`COMPONENT` 局部 → 全局坐标变换（已 26/26 底层焊盘 `0.00 mil` 实证）**：
     - 顶层元件（`layerId == 1`）：`(lx, ly)` 逆时针旋转 `+angle` 后平移 `+(cx, cy)`。
     - 底层元件（`layerId == 2`）：先翻转局部 Y（`ly → -ly`），再逆时针旋转 `+angle` 后平移 `+(cx, cy)`，并翻转焊盘/丝印层号（`Top ↔ Bottom`, `TopSilk ↔ BottomSilk`）。
   - **铜皮真实几何（已核实重大利好）**：
     - `POUR` 存覆铜边框与属性（`layerId`/`netName`/`order`），而 **`POURED`**（键式 id `["POURED", pour_id]`）**已直接缓存嘉立创EDA计算好的真实铜皮多边形与热焊盘/焊盘避让挖空洞**（`pourFill[].fill=true` 为带洞铜皮多边形，`fill=false` 为热焊盘/网格描边）！
     - 实测存在已删 `POUR` 遗留的历史悬空 `POURED`（如 `rev3-4layer` 中 18 条 `POURED` 仅 4 条对应有效 `POUR`），解析时必须严格按活跃 `POUR.id` 过滤。
     - 内电层由 **`LAYER_FILL`**（键式 id `["LAYER_FILL", layerId]`）提供真实内电层填充多边形；仅当有效 `POUR` 缺失 `POURED` 时才回退到几何布尔扣减。
   - **丝印文字（已核实）**：包含两类来源——独立文字 `STRING` 与器件挂接属性 **`ATTR`**（如 `key="Designator"`、`valueVisible=true`、`layerId ∈ {3, 4}`，且需同时兼容 `groupID` 与 `groupId` 两种字段拼法），两者均携带完整的 `x/y/fontSize/strokeWidth/origin/angle/mirror/reverse/expansion`。
   - **安全写回差分校验原则（真实板实测所得）**：存量嘉立创导出文件自身可能带有历史遗留的 Schema 告警（如旧版 `inactiveColor` 或 `ruleState` 类型）；写回校验必须采用**差分对比**（新增结构/引用/几何错误 = `0` + 写入行单条严格 Schema 通过），而非因为原板未改动行的历史告警误拒写回。
3. **双索引构建**：
   - **空间索引**：按物理层构建 `shapely.STRtree`（R-Tree），将邻域碰撞查询压到毫秒级，支持 500+ 器件大板。
   - **电气拓扑图**：使用 `networkx` 按 `netName` 对同网络相交的 `PAD`、`VIA`、`LINE`、铜皮建图，支持真实电气最短路长度计算。

---

### 模块 2：六大确定性空间原语

| 优先级 | 原语 | 底层算法 | 输出价值 |
| :--- | :--- | :--- | :--- |
| **P0** | `inspect_board_summary` | 解析板框面积、层栈、器件/过孔密度、铺铜率、嘉立创 `10×10cm` 免费打样边界与最小过孔规则 | 给 Agent 极低 Token 成本的全局第一印象 |
| **P0** | `audit_silkscreen` + `fix_silkscreen` | 字符包围盒与焊盘/阻焊开窗/板边/其他丝印多边形求交；修复时围绕器件生成 16 个候选位（0°/90°），按评分函数（避焊盘 > 不出板边 > 不重叠 > 近归属器件 > 统一阅读朝向）贪心+模拟退火重排 | 最稳、零电气风险的「感知 → 修复 → 前后对比」闭环 |
| **P0** | `check_return_path` | 识别高速/差分/时钟网络（正则 + 自动推断 `USB/DP/DM/CLK/ETH/DDR/SDIO`），将走线膨胀后投影至相邻参考层计算 `track_buffer - ref_copper`，量化跨分割缝隙长度与坐标 | 传统 DRC 完全无法检出的高频回流隐患 |
| **P0** | `check_decoupling_loops` | 结合原理图/网表识别跨接 `VCC–GND` 的去耦电容，在 PCB 拓扑图上跑 Dijkstra 最短路，统计到 IC 电源脚的真实走线长度与过孔数 | 揪出“视觉很近、实际绕远路”的假去耦电容 |
| **P1** | `query_region` / `find_free_space` | R-Tree 范围检索周围器件与走线；最大空白矩形算法（Maximal Empty Rectangle）搜索满足目标封装尺寸的空位 | 赋能布局/改版 Agent，避免盲目挪动器件碰撞 |
| **P1** | `analyze_congestion_and_edge` | 网格化统计走线与过孔密度生成热力图；检测距板边/V-Cut `< 1.0mm` 的贴片脆性器件（如 MLCC） | 提前规避布线拥堵死胡同与切板崩件风险 |

---

### 模块 3：VLM 视觉提示渲染器（Visual Prompting / Set-of-Mark）

针对每类缺陷或待审模块，渲染 `1024×1024` 高对比度局部诊断特写 PNG（使用 `Pillow` 作为零系统依赖默认渲染后端，确保 Windows/macOS/Linux 评审复现零坑）：

1. **语义图层提纯预设**：
   - `silkscreen_audit`：黑底 + 灰焊盘/开窗 + 亮白正常丝印 + 亮红冲突丝印 + 淡黄器件外框
   - `return_path_audit`：亮红目标高速走线 + 半透明青色相邻参考层铜皮 + 亮黄斜线高亮跨分割缝隙 + 虚线过孔标注
   - `power_loop_audit`：橙色 IC 电源脚 + 绿色去耦电容 + 粗紫线实际最短回路 + 长度数值标签
   - `congestion_map`：板框轮廓 + 半透明红黄蓝密度热力图 + 热点编号 `#1/#2/#3`
2. **Set-of-Mark 视觉锚点规范**：
   - 四周绘制 `mm` 绝对坐标刻度尺 + 浅灰 `1mm/2mm` 参考网格；
   - 每个缺陷点叠加醒目编号圆圈（`#1`, `#2`），与 JSON 中的 `finding_id` 严格一一对应；
   - 支持一键拼接「修复前 vs 修复后」左右对比图，便于人工评审与演示视频展示。

---

### 模块 4：安全写回与官方工具链桥接

1. **快照与回滚**：写回前自动将目标 `.epcb2` 备份到 `<project>/.pcb-eye-backup/<timestamp>/`，`pcb-eye rollback` 一键恢复。
2. **合规增量补丁**：严格递增当前文件最大 `ticket`，仅写入修改的丝印文本记录，不破坏原工程其他未改动图元。
3. **双重校验闭环**：
   - 静态格式校验：调用 `node <easyeda-format-skill>/validate-source.js --json <file.epcb2>` 确认结构合法；
   - 动态工程校验：在本地桌面客户端运行时联动 `lceda-pro doctor` 及官方 DRC 接口复验。

---

## 三、技术栈选型

- **核心语言**：Python 3.10+（推荐 `uv` 管理虚拟环境）
- **计算几何与索引**：`shapely >= 2.0`（内置 C++ GEOS `STRtree`）
- **电气拓扑最短路**：`networkx`
- **2D 渲染**：`Pillow`（零系统依赖，跨平台最稳）；可选 `matplotlib` 做评测图表
- **协议层**：标准库 `argparse`（零依赖稳健 CLI）+ 官方 `mcp` Python SDK（`FastMCP` stdio Server）
- **质量保障**：`pytest` 单元测试 + `ruff` 代码检查

---

## 四、6 周冲刺排期（2026-12-28 → 2027-02-12）

| 周次 | 日期 | 核心目标与交付物 |
| :--- | :--- | :--- |
| **Week 1** | 12.28 – 01.03 | 建仓与连续 Commit 启动；获取官方 `easyeda-format-skill` 与 ≥3 个真实 `.eprj3` 工程；跑通 `.epcb2` 解析器、坐标变换、基础渲染出图（验证旋转与底层镜像 100% 吻合嘉立创EDA） |
| **Week 2** | 01.04 – 01.10 | 完成 4 个 P0 空间原语：`inspect_board_summary`、`audit_silkscreen`、`check_return_path`（含铺铜扣减）、`check_decoupling_loops`（拓扑最短路） |
| **Week 3** | 01.11 – 01.17 | 完成 VLM 视觉提示渲染器（4 套预设视图 + Set-of-Mark 网格编号）；跑通 `FastMCP` 接入 Claude Code / Cursor / QwenCode 实测看图审板 |
| **Week 4** | 01.18 – 01.24 | 完成 `fix_silkscreen` 避让求解器 + `dry-run` 拼接对比图 + 快照回滚 + `validate-source.js` / `lceda-pro` 联调；补齐 P1 原语（`query_region`、`find_free_space`、拥塞与板边检测） |
| **Week 5** | 01.25 – 01.31 | 构造 15~20 个典型缺陷用例，完成「裸 VLM 全图」vs「接入 `pcb-eye`」量化 Benchmark（检出率、误报率、定位误差、Token 消耗）；300+ 器件大板性能压测与边界加固 |
| **Week 6** | 02.01 – 02.10 | 完善 `pcb-eye doctor`、复现文档、目标验收表、中英文 README；录制 3 分钟真机实操演示视频；留 2 天缓冲期于 02.12 前提交 |
