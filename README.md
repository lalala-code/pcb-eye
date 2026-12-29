# pcb-eye (`lceda-spatial-eye`)

[![CI](https://github.com/lalala-code/pcb-eye/actions/workflows/ci.yml/badge.svg)](https://github.com/lalala-code/pcb-eye/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](pyproject.toml)
[![License: MITNC-1.1](https://img.shields.io/badge/license-MITNC--1.1-orange.svg)](LICENSE)
[![MCP Tools: 10](https://img.shields.io/badge/MCP_Tools-10-brightgreen.svg)](#六cli-命令与-10-个-mcp-工具参考)

`#嘉立创EDA AI生态热身赛` · `工具生态赛道（CLI + MCP）` · `兼容 AI Agent 赛道（Skill）` · `MITNC-1.1` · `Python >= 3.10`

> 给所有 PCB Agent 装上“眼睛”的**零训练空间感知与视觉审查引擎**（面向嘉立创EDA专业版 `.eprj3` / `.epcb2` 工程，提供 **13 命令 CLI + 10 原子 MCP Server + Agent Skill + 无头 `lceda-pro` 官方 DRC 自动回滚闭环**）

本项目面向 **嘉立创EDA「AI 驱动硬件开发工具生态热身赛」**（截止日期：**2027-02-12**），主攻 **工具生态赛道**，同时通过配套的 [pcb-visual-review Skill](skills/pcb-visual-review/SKILL.md) 支持无缝组合进入 **AI Agent 赛道**。

> **实机演示视频（1080p）**：待录制上传 B 站与 GitHub Release 后填入直链；完整 3 分钟录屏提纲与一键沙盒演示脚本见 [docs/demo-script.md](docs/demo-script.md) 与 [scripts/run_demo.ps1](scripts/run_demo.ps1)。

---

## 一、核心痛点与破局思路

当前绝大多数 PCB AI Agent 直接读取 `.epcb2` 文本或直接把整板图喂给多模态大模型（VLM），存在两大根本瓶颈：

1. **纯文本“空间盲” + 上下文爆炸**：一块真实 4 层板（295 器件）的 `.epcb2` 多达 **28,631 行 / 4.9 MB（≈ 125 万 Tokens）**，既撑爆上下文，又无法让大模型靠坐标 JSON 准确判断高速跨分割、去耦走线真实回路或丝印碰撞。
2. **裸 VLM 直看全板图导致物理遮挡与像素幻觉**：全板图下内层参考平面（Inner1/Inner2）和底层丝印 **100% 被遮挡**，小过孔、细走线和丝印压焊盘往往不足 `14 px`（小于 ViT 单个 Patch），且肉眼极易被“物理靠得很近、实际绕远路”的假去耦电容误导。

**`pcb-eye` 解决方案：零模型训练，确定性计算几何 + 视觉提示渲染（Visual Prompting / Set-of-Mark）+ 现成 VLM 零样本复核 + 安全写回闭环。**

- **0 训练 / 0 GPU / 模型无关**：无需微调权重或本地显卡，可直接接入 Claude Code、Cursor、QwenCode 与任意 VLM。
- **100% 确定性几何与拓扑引擎**：直接解析 `.epcb2` 多段 `ticket` 日志流，构建 Shapely 空间 IR、`STRtree` R-Tree 索引与 NetworkX 电气拓扑图，空间定位精度 **`0.000 mm`**。
- **高对比度 Set-of-Mark 诊断特写**：自动按缺陷 ROI 裁切（平均 **3.27×** 有效光学放大，去耦视图自动包络整条电源+地回路无裁切），提纯语义图层并叠加 `mm` 坐标刻度尺、器件位号/焊盘编号、`#1/#2` 编号锚点、回路电感估算与底部金色修复建议条，文本 Token 相比原文件压缩 **99.12%**。
- **零电气风险的安全写回闭环**：丝印冲突自动避让重排（Dry-Run 前后对比图 → 全板 5 项按缺陷指纹与严重度零回退比对 `full_audit_diff` → `confirm_token` 二次确认 → `.pcb-eye-backup/` 快照备份 → 严格写入 `PCB` 区段末尾 → 官方 `validate-source.js` / `lceda-pro format validate` 差分校验 `delta=0` + 报错来源归因 → 一键 SHA-256 精确回滚）。

---

## 二、真实官方案例视觉实证

以下 4 张诊断图均由 `pcb-eye` 直接解析真实官方 `.eprj3` 工程实时渲染生成（无人工修图）：

| 1. 真实 4 层板内层回流跨孔洞（`return_path_audit`） | 2. 真实 2 层板“假近真远”去耦回路（`power_loop_audit`） |
| :---: | :---: |
| ![4层板USB_DM跨Inner1参考铜皮孔洞](docs/images/case03-return-path-audit.png) | ![RA6E2真板U1到C7假近去耦回路](docs/images/case02-power-loop-audit.png) |
| `case-03-rev3-4layer`：顶层 `USB_DM` 跨越 Inner1 空洞 **2.53 mm**（`#1`），同图检出 `USB_DP`/`USB_DM` 跨层过孔切换 `GND->5V` 参考平面缺连通桥接电容（`#2/#3`）及位号上下文与底部修复建议 | `case-02-ra6e2-mcu`：绕空洞铜皮测地线实测 `U1.42->C7` 真实回路 **`16.8 mm (~14.1 nH)`**（直线仅 `0.88 mm`）与 `U1.45->C8` **`14.3 mm (~12.2 nH)`**，默认视野完整包络全部回路路径 |

| 3. 真实 4 层板丝印自动避让前后对比（`16 -> 0` 冲突） | 4. 真实 4 层板布线拥塞热力图（`congestion_map`） |
| :---: | :---: |
| ![4层板丝印自动避让前后对比](docs/images/case03-silkscreen-before-after.png) | ![4层板布线拥塞热力图](docs/images/case03-congestion-map.png) |
| 16 处压过孔冲突（含中文丝印 `>_ AI 画板`）一键清零，官方差分校验 `delta=0` | 自动识别 295 器件板卡 Top 5 高密度走线/过孔拥塞热点（`#1 ~ #5`） |

---

## 三、四层技术架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  外部消费者：Claude Code / Cursor / QwenCode / 任意 VLM 审图 Agent / CLI   │
└───────────────────────────────▲───────────────────────▲─────────────────┘
                                │ MCP (stdio, 10 Tools) │ CLI (JSON + PNG)
┌───────────────────────────────┴───────────────────────┴─────────────────┐
│  第 4 层：接口与协议层 (FastMCP Server + CLI + doctor 自检 + 审图 Skill)   │
├─────────────────────────────────────────────────────────────────────────┤
│  第 3 层：VLM 视觉提示渲染器 (Visual Prompting / Set-of-Mark Renderer)    │
│   · ROI 智能裁切 · 4 套语义预设 · mm 网格刻度 · #1/#2 锚点 · 中文字体回退  │
├─────────────────────────────────────────────────────────────────────────┤
│  第 2 层：确定性空间引擎 (Spatial Engine)         │  安全写回与护栏层      │
│   · R-Tree 空间索引 (Shapely STRtree)            │  · Dry-Run 对比图预览  │
│   · POURED 真实挖空铜皮 + NetworkX 拓扑最短路      │  · 丝印自动避让求解器  │
│   · 6 大空间原语 (总览/丝印/跨分割/回路/空位/拥塞) │  · 快照回滚 + 差分校验 │
├─────────────────────────────────────────────────────────────────────────┤
│  第 1 层：.eprj3 / .epcb2 多段日志流解析与统一空间 IR                     │
│   · 按 DOCHEAD 切分 PCB/FOOTPRINT/FONT · (ticket, client) 冲突判优       │
│   · 顶/底层局部封装全局变换（含 0.00 mil 实证底层 Y 镜像）· mil ↔ mm 统一  │
└─────────────────────────────────────────────────────────────────────────┘
```

详细算法与格式规范见 [docs/architecture.md](docs/architecture.md)，赛事调研与选题记录见 [docs/contest-background.md](docs/contest-background.md)。

---

## 四、量化评测结果（AC-07 实测）

基于 3 份官方真实 `.eprj3` 工程 + **26 项 Ground-Truth 缺陷与阴性对照用例**（含悬空/孤立铜岛假桥接电容 vs 真连通桥接电容、绕铜皮空洞测地线、断地去耦 `DECOUPLING_UNROUTED_GROUND`、多 IC 共享去耦电容）+ **500 器件 4 层大板压测**，由 [benchmarks/run_benchmark.py](benchmarks/run_benchmark.py) 一键实测生成（完整报告见 [benchmarks/results/benchmark_report.md](benchmarks/results/benchmark_report.md)）：

| 核心指标 | 裸文本 / 裸 VLM 全板直看（物理/上下文瓶颈） | 接入 `pcb-eye` 引擎（确定性实测） | 提升幅度与工程价值 |
| :--- | :---: | :---: | :--- |
| 26 用例缺陷检出率（Recall / 漏报率 FNR） | 7/18 内层/底层缺陷 **100% 物理遮挡**；10/18 缺陷 <14px ViT Patch 或被遮挡 | **Recall 100.0% / FNR 0.0%**（TP=20 / FN=0） | 矢量几何 + 避空洞测地线 + 独立铜岛连通图彻底消除遮挡与误判 |
| 误报率（FPR，6 项阴性对照） | 易误判“假近真远”电容与电源轨 | **0.0%**（FP=0 / TN=6） | 精确区分高速网 vs `USB_VBUS`、真连通 vs 悬空/孤岛桥接电容及安全余量 |
| 空间定位精度（误差均值） | 无精确坐标 | **0.000 mm**（最大 `0.001 mm`） | 精确到焊盘/过孔/丝印几何中心 `(x, y) mm` |
| ROI 诊断图有效光学分辨率 | 4 层板全图约 `13.7 px/mm` | 平均提升 **3.27×** | 自动裁切完整回路/缺陷 ROI + `mm` 网格 + `#1/#2` 锚点 + 修复建议 |
| 4 层板输入 Token 消耗 | 直喂 `.epcb2` 约 **1,248,341 tokens** | 摘要 JSON + 1 张 1024px 诊断图 ≈ **11,798 tokens** | 文本 Token 压缩 **99.12%**（~106× 降本） |
| 真实 4 层板丝印自动避让 | N/A（无法安全写回） | **`16 -> 0` 冲突**（100% 消除） | 支持 Dry-Run 对比图 + 全板指纹/严重度零回退比对 + SHA-256 精确回滚 |
| 写回官方差分校验通过率 | N/A | **100.0%**（3/3 真实板 `delta=0`） | 严格写入 `PCB` 区段末尾 + `validate-source.js` 差分归因护栏 |
| 500 器件 4 层大板压测 | 上下文严重溢出 / 渲染失真 | **1,421.5 ms**，峰值内存 **12.71 MB** | 满足 300+ 器件大板秒级响应与低内存目标（另已实测通过 35MB 6L H610 与 38MB X86-PC 1,060+ 器件主板 0 崩溃压测） |

### 多模型厂商同一任务兼容性实测（4 大全球厂商 / 5 模型 100% 满分通过）

使用同一真实 4 层板任务（`case-03-rev3-4layer`：总览 + `RET-001` 跨空洞 + `DEC-001` 去耦回路 + 顶层丝印 Dry-Run 预演 + Set-of-Mark 诊断图复核），由 [benchmarks/run_multi_model_eval.py](benchmarks/run_multi_model_eval.py) 与 MCP 客户端统一实测（评分器已升级为实时 JSON 动态基准 + 严格数值容差/词边界/写保护校验；完整回复与判分明细见 [multi_model_compatibility.md](benchmarks/results/multi_model_compatibility.md)）：

| 模型厂商 | 模型名称 | 接入模式 | 形态 | 工具调用 | 5 项客观得分 | 耗时 (s) | 总 Token | 结果 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | OpenAI 兼容 Tool Loop | Text | 6 次 | **5 / 5** | 31.70 | 27,473 | ✅ **PASSED** |
| **Alibaba (Qwen)** | `qwen-plus` | DashScope Tool Loop | Text | 6 次 | **5 / 5** | 39.07 | 27,645 | ✅ **PASSED** |
| **Alibaba (Qwen-VL)** | `qwen3-vl-plus` | DashScope Tool + Set-of-Mark 看图 | **VLM** | 6 次 | **5 / 5** | 43.47 | 28,669 | ✅ **PASSED** |
| **MiniMax** | `MiniMax-M4` | MiniMax Tool + Set-of-Mark 看图 | **VLM** | 6 次 | **5 / 5** | 49.75 | 27,818 | ✅ **PASSED** |
| **OpenAI (GPT / Codex)** | `Codex / ChatGPT` | MCP 客户端端到端实测 | **VLM** | 6 次 | **5 / 5** | - | - | ✅ **PASSED** |

### 嘉立创EDA专业版 `4.1.140` 实机官方 DRC 联动验证

在本机已安装的 **嘉立创EDA专业版 `4.1.140`** 上，通过 `pcb-eye drc` 无头调用官方 `eda.pcb_Drc.checkDetailed` 对真实 4 层板（`case-03-rev3-4layer`）做写回前后对比实测：

| 验证维度 | 嘉立创EDA专业版 4.1.140 官方 DRC | `pcb-eye` 引擎 | 工程结论 |
| :--- | :---: | :---: | :--- |
| 修复前：丝印压过孔 / 高速跨分割与换层 / 去耦回路与共享电容 / 拥塞 | **0 条告警**（传统 DRC 仅查电气间距/连通/网表，原板仅 1 条网表未同步告警） | **检出 49 处真实风险**（20 丝印 + 17 回流含 5 跨空洞与 12 跨层切换 `GND->5V` + 7 去耦含 6 长回路与 1 共享电容 `C5` + 5 拥塞热点，绕空洞测地线全铜路径 `0.000 mm` 悬空） | 精准补齐传统 EDA DRC 的空间与 SI 盲区 |
| 修复后（`fix-silkscreen --apply`）：重新加载与官方 DRC | **无头打开成功**，`Clearance/Physical/Connection` 均为 `0`，总违规 `1 -> 1`（**新增 DRC 违规 = 0**） | TopSilk 冲突 **`16 -> 0`**，全板风险 `49 -> 33`（指纹与严重度 `ZERO_REGRESSION`），官方校验 `delta=0`，SHA-256 回滚 `EXACT` | 写回的 `.epcb2` 完全符合嘉立创客户端解析规范，零电气副作用 |

### 三份官方真实 `.eprj3` 实测基线

| 工程目录 | 层数 | 器件 / 焊盘 / 走线 / 过孔 | `.epcb2` 体积 / 行数 | 全量审计耗时 | 峰值内存 | TopSilk 自动修复 | 官方差分校验 & 回滚 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `case-01-eprj3-example` | 2L | 12 / 25 / 2 / 0 | 129.5 KB / 565 行 | **66.5 ms** | 1.14 MB | `0 -> 0` | PASS (`delta=0`) / EXACT |
| `case-02-ra6e2-mcu` | 2L | 35 / 164 / 677 / 113 | 2,185.9 KB / 5,920 行 | **1,158.1 ms** | 19.76 MB | `1 -> 0` | PASS (`delta=0`) / EXACT |
| `case-03-rev3-4layer` | **4L** | **295 / 719 / 2,475 / 380** | 4,907.0 KB / 28,631 行 | **2,172.6 ms** | 41.56 MB | **`16 -> 0`** | PASS (`delta=0`) / EXACT |

---

## 五、完整安装与一键复现指南

### 1. 环境要求

- **Python** `>= 3.10`（推荐使用 `uv` 管理虚拟环境；实测 Python 3.12）
- **Node.js** `>= 18`（推荐，用于联动官方 `easyeda-format-skill` 的 `validate-source.js` 做写回差分护栏）
- **嘉立创EDA专业版客户端** `>= V4.1.70`（可选，用于联动 `lceda-pro` CLI 做桌面端 DRC 复验）

### 2. 安装依赖、官方校验器与 3 份真实评测板

```bash
# 1. 创建虚拟环境并安装全部依赖（shapely / networkx / pillow / mcp / pytest / ruff）
uv sync --extra dev

# 2. 拉取嘉立创官方格式校验脚本（零依赖，供 validate 与写回差分护栏自动识别）
git clone --depth 1 https://github.com/easyeda/easyeda-format-skill.git vendor/easyeda-format-skill

# 3. 一键稀疏拉取 3 份官方真实 .eprj3 工程到 benchmarks/samples/
uv run python benchmarks/fetch_samples.py

# 4. 运行环境自检，确认 Python / 依赖 / Node / 官方校验器状态均为 OK
uv run pcb-eye doctor
```

### 3. 一键跑通全量测试、Benchmark 与 3 分钟演示闭环

```bash
# 运行全部 55 项单元与真实板集成测试 + Ruff 代码检查
uv run ruff check .
uv run pytest -v

# 一键复现 AC-07 量化评测报告（3 块真实板 + 26 用例 + 500 器件 4L 压测）
uv run python benchmarks/run_benchmark.py --out benchmarks/results

# Windows 一键演示脚本（在隔离沙盒目录运行，不修改原 benchmarks/samples/）
powershell -ExecutionPolicy Bypass -File scripts/run_demo.ps1
```

---

## 六、CLI 命令与 10 个 MCP 工具参考

### 1. CLI 命令速查（输入 / 输出说明）

| 命令 | 说明 | 输入 / 关键输出 |
| :--- | :--- | :--- |
| `pcb-eye doctor [--json]` | 环境与官方工具链自检 | 输出 Python、依赖库、Node、`validate-source.js`、`lceda-pro` 就绪状态 |
| `pcb-eye inspect <path> [--probe] [--json]` | 解析 `.eprj3` 目录或 `.epcb2` 多段日志流 | 输出文档段数、图元统计、层栈、畸形行计数与坐标探针 |
| `pcb-eye validate <board.epcb2> [--doc PCB] [--json]` | 调用官方 `validate-source.js` 做 Schema/引用校验 | 输出官方错误计数与明细 JSON |
| `pcb-eye drc <project.eprj3> [--json]` | 无头调用本机嘉立创EDA专业版 CLI (`lceda-pro`) 执行官方 DRC | 自动打开工程 → 激活 PCB → `eda.pcb_Drc.checkDetailed` → 自动销毁无头会话 |
| `pcb-eye audit <path> --all --out <dir> [--render-top N] [--stitch-radius-mm R]` | 运行全部 P0+P1 空间体检并渲染 Top-N 特写 | 生成 `audit_report.json`、`audit_report.md` 及带 `#1/#2` 的诊断 PNG |
| `pcb-eye render <path> --preset <preset> [--finding ID] --out <png>` | 渲染整板视图（4 套）或 VLM 诊断特写（4 套） | 预设：`overview/top/bottom/inner` 与 `silkscreen_audit/return_path_audit/power_loop_audit/congestion_map` |
| `pcb-eye query <path> --x <mm> --y <mm> --radius <mm>` | R-Tree 局部近邻空间感知 | 返回半径内器件、网络、过孔、丝印及空余面积比例 |
| `pcb-eye free-space <path> --width <mm> --height <mm> --layer top` | 最大空白矩形（MER）空位搜索 | 返回零碰撞候选放器件中心坐标 `(x, y) mm` 与矩形框 |
| `pcb-eye fix-silkscreen <path> --dry-run --diff-out <png>` | 丝印自动避让预演 | 生成左右拼接对比图、移动计划、全板 5 项零回退比对（`full_audit_diff`）、差分校验归因与 `confirm_token` |
| `pcb-eye fix-silkscreen <path> --apply [--verify-drc]` | 安全写回丝印坐标（可选无头官方 DRC 复验） | 自动备份 → 写入 `PCB` 段 → `validate-source.js` / `lceda-pro format validate` 差分校验 + 全板零回退拦截 → 启用 `--verify-drc` 时新增 DRC 违规自动回滚 |
| `pcb-eye rollback <path>` | 一键恢复到最近一次写回前快照 | 逐字节恢复 `.epcb2` 并输出 SHA-256 校验结果 |
| `pcb-eye setup-mcp --client cursor\|claude-code\|codex\|json [--write]` | 自动化生成或写入 MCP 客户端注册配置 | 一键安全合并 `.cursor/mcp.json`、`~/.codex/config.toml` 或输出 Claude Code / 标准 JSON 配置 |
| `pcb-eye mcp` | 启动 stdio MCP Server | 暴露全部 10 个原子工具供 Agent 客户端调用 |

### 2. MCP Server 10 个原子工具与客户端接入配置

| # | MCP Tool 名称 | 返回形态 | 核心能力 |
| :---: | :--- | :--- | :--- |
| 1 | `pcb_load_summary` | JSON | 尺寸、层栈、覆铜率、嘉立创 `10×10cm` 与过孔工艺风险总览 |
| 2 | `pcb_audit_silkscreen` | JSON | 丝印压焊盘/过孔/出板边/互撞精确定位 |
| 3 | `pcb_audit_return_path` | JSON | 高速/差分/时钟走线跨参考平面分割/空洞、跨层过孔缺连通缝合过孔（`RETURN_PATH_MISSING_STITCH_VIA`）与参考平面切换缺**同参考铜岛实连通**桥接电容（`RETURN_PATH_REF_PLANE_CHANGE`，悬空或孤立铜岛均不会误消警）量化 |
| 4 | `pcb_audit_decoupling` | JSON | NetworkX + 避铜皮空洞测地线真实去耦走线/过孔回路长度（`0.000 mm` 穿空洞）、断地告警（`DECOUPLING_UNROUTED_GROUND`，禁止伪造闭环）、环路面积（`mm^2`）、寄生电感估算（`nH`）、假近电容与多 IC 共享去耦电容（`DECOUPLING_SHARED_CAP`）识别 |
| 5 | `pcb_audit_board_edge_and_congestion` | JSON | 距板边高危 MLCC 检测 + 网格化布线/过孔拥塞热点 |
| 6 | `pcb_query_spatial_context` | JSON | R-Tree 局部近邻查询 + 可选 `find_free_space_mm=[w, h]` 空位搜索 |
| 7 | `pcb_render_diagnostic_view` | `[TextContent, ImageContent]` | 多模态直出 1024px Set-of-Mark 诊断特写 PNG + 锚点映射 JSON |
| 8 | `pcb_fix_silkscreen` | `[TextContent, ImageContent]` | `dry_run` 生成对比图与 `confirm_token`；`apply` 强制核验令牌 + 备份 + 差分校验 + 可选 `verify_drc` 自动回滚 |
| 9 | `pcb_run_official_drc` | JSON | 无头调用本机嘉立创EDA专业版 CLI (`eda.pcb_Drc.checkDetailed`) 执行官方 DRC 并自动清理会话 |
| 10 | `pcb_rollback_snapshot` | JSON | 一键恢复最近一次写回前快照并做 SHA-256 逐字节一致性验证 |

#### 一键自动化注册 MCP（支持 Cursor / Codex / Claude Code / 通用 JSON）

无需手动拼接绝对路径，直接运行内置配置生成器即可安全合并写入或打印注册命令：

```bash
# Cursor：自动安全合并写入 .cursor/mcp.json（保留已有其他 MCP 服务器）
uv run pcb-eye setup-mcp --client cursor --write

# Codex：幂等追加写入 ~/.codex/config.toml
uv run pcb-eye setup-mcp --client codex --write

# Claude Code：打印带当前仓库绝对路径的一键注册命令
uv run pcb-eye setup-mcp --client claude-code

# 其他兼容 MCP 客户端：输出标准 mcpServers JSON 片段
uv run pcb-eye setup-mcp --client json
```

手动配置时，也可在客户端的 MCP 配置文件（如 Cursor `.cursor/mcp.json`、Claude Desktop / QwenCode `settings.json`）中添加：

```json
{
  "mcpServers": {
    "pcb-eye": {
      "command": "uv",
      "args": [
        "--directory",
        "/绝对路径/到/jlcaitool",
        "run",
        "pcb-eye",
        "mcp"
      ]
    }
  }
}
```

或在 **Claude Code** 中直接通过一行命令注册：

```bash
claude mcp add pcb-eye -- uv --directory /绝对路径/到/jlcaitool run pcb-eye mcp
```

配套审查工作流可直接加载 [skills/pcb-visual-review/SKILL.md](skills/pcb-visual-review/SKILL.md) 作为 Agent Skill。

---

## 七、失败处理、安全护栏与工程排查记录

为满足真实硬件工程的安全性与高容错需求，本项目将开发与实测过程中遇到的关键边界问题与恢复机制沉淀如下：

| 异常/边界场景 | 触发原因 | `pcb-eye` 护栏与自动处理机制 | 人工恢复 / 排查命令 |
| :--- | :--- | :--- | :--- |
| **写回后官方校验报错新增** | 补丁字段非法或破坏了文档段结构 | `append_pcb_records` 严格插入在首个 `DOCHEAD(PCB)` 段尾（不越界写入 `FOOTPRINT`/`FONT` 段），`apply` 自动调用 `validate-source.js` 做差分校验；若 `new_error_delta > 0` 或新增行出现任意报错，**自动拒绝生效并回滚原文件** | `uv run pcb-eye rollback <project_dir>`（带 SHA-256 核对） |
| **原板自带历史 Schema 告警归因** | 真实 4 层板（`case-03`）在 `validate-source.js` 下原有 81 条历史报错；此前强制 `--doc PCB` 还会产生 54 条伪 `EXPECTED_DOC_TYPE_MISMATCH` 警告 | ① 已取消对多段 `.epcb2` 强制传 `--doc PCB`，54 条伪警告清零（`68 -> 14`）；② 经与嘉立创EDA专业版 `4.1.140` 内置 `lceda-pro format validate` 交叉比对，81 条中 **76 条**（`SCHEMA_TYPE: 68` / `SCHEMA_MIN: 6` / `SCHEMA_PATTERN: 2`）属旧版 `validate-source.js` Schema 版本漂移，新版客户端仅报 5 条历史 `SCHEMA_REQUIRED`（1 条缺 `preferenceConfig` + 4 条缺 `display`）；③ 差分校验输出 `error_attribution` 自动区分 `inserted_by_pcb_eye` 与历史漂移 | `uv run pcb-eye validate <board.epcb2>` |
| **局部修复引入全板回归风险** | 局部丝印重排若发生坐标越界或解析异常，可能意外影响全板其他检查项（甚至旧问题消失 + 新问题出现造成总数不变） | `fix_silkscreen` 在内存重解析补丁后自动按**缺陷指纹（实体身份）与严重度级别**对全板 5 项审计做前后比对（`compute_full_audit_diff`），只要非丝印检查项存在任意新增指纹或严重度升级（`non_silkscreen_regression=true`），立即阻断写回（`status="blocked_by_regression"`） | 查看 `fix-silkscreen` 输出的 `board-diff: ZERO_REGRESSION` |
| **Windows UTF-8 BOM / 损坏的 MCP 配置文件** | Windows 编辑器保存的 `.cursor/mcp.json` 带 UTF-8 BOM，或用户手工编辑留下语法错误 | `setup-mcp` 统一以 `utf-8-sig` 读取保留原有全部 MCP 服务器；遇到非法 JSON 或非 Object 根结构时**直接报错拒绝覆盖**，绝不静默清空用户原配置 | `uv run pcb-eye setup-mcp --client cursor`（先预览再加 `--write`） |
| **MCP 误调用 `apply` 未经确认** | Agent 试图跳过预演直接修改用户工程文件 | MCP 端 `pcb_fix_silkscreen(mode="apply")` 强制校验来自 `mode="dry_run"` 的 12 位 `confirm_token`，缺失或令牌不匹配立即抛出拒绝异常 | 先调用 `mode="dry_run"` 展示对比图，人工确认后再传 `confirm_token` |
| **写回后二次扫描误读备份文件** | `.pcb-eye-backup/` 位于工程目录内且字母序先于 `pcb/` | `discover_project()` 已显式忽略 `.pcb-eye-backup/`、`.git/` 等目录并增加回归单测 | `uv run pcb-eye inspect <project_dir>` 核对解析到的 `pcb_files` |
| **缺失 Node.js / 官方校验器 / `lceda-pro`** | 离线环境或未安装桌面客户端 | `pcb-eye doctor` 明确分级报告缺失项；解析、全部 6 大空间分析与渲染完全不依赖 Node 或桌面客户端，可独立运行 | `uv run pcb-eye doctor --json` |
| **空板 / 夹杂坏行 / 缺失板框** | 手动编辑中断或异常导出的 `.epcb2` | 解析器逐行容错捕获至 `malformed_lines`；几何、分析、5 套渲染与 Dry-Run 均支持无板框/空图元优雅降级（0 崩溃，见 [test_benchmark_and_edge_cases.py](tests/test_benchmark_and_edge_cases.py)） | `uv run pcb-eye inspect <board.epcb2> --json` 查看 `malformed_lines` |
| **Windows 默认 GBK 终端编码** | Windows `cmd.exe` / PowerShell 未切 UTF-8 时，旧版 `mm²` 等字符或特殊符号可能触发 `UnicodeEncodeError` | CLI 入口启用 `_configure_safe_stdio()`（`errors="replace"`）并统一使用跨编码安全的 `mm^2` / `cm^2` 输出，已在 `PYTHONIOENCODING=gbk` 下通过回归单测 | `uv run pytest tests/test_benchmark_and_edge_cases.py -k gbk` |
| **未拉取真实样本直接跑评测** | 刚克隆仓库未执行 `fetch_samples.py` 时运行 `benchmarks/run_benchmark.py` | 自动优雅跳过真实板基线、完整执行合成缺陷与 500 器件压测并生成报告，同时提示一键拉取命令 | `uv run python benchmarks/fetch_samples.py` |
| **真实 `.epcb2` 格式实测避坑** | ① `POURED` 坐标采用 **10-mil** 缩放且含已删 `POUR` 残留；② 底层元件镜像为**先翻转局部 Y 再 CCW 旋转 `+angle`** | 已在 3 份真实板上用走线端点 **0.00 mil** 误差验证并固化在 `spatial_ir.py` / `transforms.py` 单元测试中 | `uv run pytest tests/test_geometry_and_renderer.py -v` |

---

## 八、目标验收结果总表（AC-01 ~ AC-08）

| 编号 | 验收项 | 验收标准 | 最终状态与验收实证 |
| :--- | :--- | :--- | :--- |
| **AC-01** | 环境自检与工程脚手架 | `pcb-eye doctor` 准确检测 Python、依赖库、Node、`lceda-pro` 与官方校验脚本状态；仓库可复现 | ✅ **已完成**（`pcb-eye doctor` 全项通过 + 官方 `validate-source.js` 集成） |
| **AC-02** | `.eprj3` / `.epcb2` 解析与几何还原 | 正确回放多段 `ticket` 日志流，完成顶/底层坐标变换（旋转/镜像），渲染与 EDA 界面一致 | ✅ **已完成**（Shapely IR + `STRtree` + 底层 26/26 焊盘 `0.00 mil` 实证 + 3 块真实板渲染校准） |
| **AC-03** | P0 空间原语（总览/丝印/跨分割/去耦） | 4 项 P0 确定性分析均输出结构化 JSON，支持 300+ 器件大板秒级执行 | ✅ **已完成**（295 器件 4 层板全量审计 **2.17 s**，500 器件 4 层压测 **1.42 s**，含独立铜岛连通校验、断地报错、避空洞测地线回路分析及 38MB 1,066 器件 PC 主板实测验证） |
| **AC-04** | VLM 视觉提示渲染器 + MCP 联调 | 支持 4 套预设视图与 Set-of-Mark 坐标网格标注；通过 FastMCP 返回多模态 `ImageContent` | ✅ **已完成**（4 套诊断预设 + 完整回路 ROI + `#1/#2` 锚点 + 器件/焊盘编号 + 电感估算 + 底部修复建议条 + 中文字体回退 + MCP 多模态实测通过） |
| **AC-05** | 丝印自动避让写回 + 安全护栏闭环 | `--dry-run` 对比图、`--apply` 快照备份、官方 `validate-source.js` 差分校验、`rollback` 回滚与客户端 DRC 复验 | ✅ **已完成**（真实 4 层板 `16 -> 0` 冲突 + 全板指纹/严重度零回退比对 + `delta=0` 归因 + **JLCEDA Pro 4.1.140 实机无头 DRC 0 新增违规** + SHA-256 精确回滚） |
| **AC-06** | P1 空间原语（近邻/空位/拥塞/板边） | 输出拥塞热力图、板边高危器件清单及可用空位推荐坐标 | ✅ **已完成**（`query` / `free-space` / `edge_congestion` + BOM 安全 `setup-mcp` 一键注册 + **10/10 MCP 工具全部就绪**） |
| **AC-07** | Benchmark 量化评测（≥3 真实工程） | ≥3 个真实 `.eprj3` 工程 + 15~20 个缺陷用例完成对比报告 | ✅ **已完成**（3 真实板 + **26 用例 Recall 100% / FNR 0% / FPR 0% / 0.000mm 误差**，见 [benchmark_report.md](benchmarks/results/benchmark_report.md)） |
| **AC-08** | 交付文档、失败处理记录与 3 分钟演示 | 完整复现指南、MCP 接入配置、失败处理记录、验收总表与实机演示脚本 | ✅ **已完成**（终稿 README + **4 厂商 5 模型 5/5 兼容性实测** + 动态严格评分器 + [3 分钟演示脚本](docs/demo-script.md) + 55/55 单测 + 双平台 CI 全绿） |

---

## 九、已知边界与局限性（Limitations）

为便于评委与使用者准确评估本工具的适用范围，明确列出当前版本（`v0.1.0`）的已知边界：

1. **写回范围有意限定在「丝印文字重排」（零电气风险边界）**：`fix-silkscreen` 仅调整冲突的 `STRING` / `ATTR` 位号坐标与朝向，不自动修改铜皮、走线或器件封装位置；默认跳过宽度 `> 12 mm` 的整板装饰大标语（除非显式传入 `--include-large`）；在极端满密 0201 板卡上可能仅减少大部分冲突而无法保证 100% 归零。
2. **纯 `.epcb2` 独立工作，暂未解析原理图 `.esch2`**：去耦电容与高速网络识别基于 `.epcb2` 内的 `PAD_NET` 连接关系、位号规则（`U*/IC*`、`C*`）与常见电源/高速网络命名正则；若工程采用非常规命名（如 `RAIL_CORE_A`），高速网络与电源轨均支持通过 `--net-patterns` / `--power-net-patterns`（及对应 MCP 参数）自定义正则覆盖。
3. **几何/拓扑分析而非全波电磁场仿真**：回流路径跨分割与去耦回路分析输出的是确定性几何缝隙长度与实际走线/过孔最短路长度，旨在快速拦截高频布局布线隐患，不能替代 HyperLynx / HFSS 等 3D 电磁场 SI/PI 仿真。
4. **桌面端无头 DRC 依赖本机安装嘉立创EDA专业版 `>= V4.1.70`**：若离线环境未安装客户端，`pcb-eye` 全部 6 大空间原语、渲染、MCP 与丝印修复（配合 `validate-source.js`）仍可独立运行，仅 `pcb-eye drc` 需本机存在 `lceda-pro` 可执行文件。
5. **量化评测对比口径透明声明**：[benchmark_report.md](benchmarks/results/benchmark_report.md) 中的「裸全板图 vs `pcb-eye`」对比基于真实板物理遮挡率、ViT `14px` Patch 分辨率、有效光学放大倍数与 Token 体积等客观可复现指标，以及 26 项 Ground-Truth 用例（20 正例 + 6 阴性对照）的确定性实测，未虚构或外推第三方收费 VLM API 分数。

---

## 十、项目目录结构

```text
jlcaitool/
├── LICENSE                                # MIT + No Capture License (MITNC-1.1)
├── .gitattributes                         # 强制 LF 行尾（防 .epcb2 CRLF 损坏）
├── pyproject.toml
├── README.md                              # 中文终稿说明、验收总表、MCP 配置与失败处理记录
├── docs/
│   ├── architecture.md                    # 四层架构、.epcb2 格式规范与 6 周排期
│   ├── contest-background.md              # 赛事规则要点与方向选型记录
│   ├── demo-script.md                     # 3 分钟真机实操录屏 / 路演脚本
│   └── images/                            # 真实官方板卡渲染的 4 张诊断展示图
├── scripts/
│   └── run_demo.ps1                       # Windows 一键真机闭环演示脚本（隔离沙盒，零污染）
├── skills/
│   └── pcb-visual-review/
│       └── SKILL.md                       # 配套 AI Agent 闭环审板 Skill
├── src/pcb_eye/
│   ├── cli.py                             # 13 个子命令 CLI 入口（含 headless `drc` 与 `setup-mcp`）
│   ├── mcp_server.py                      # 10 原子工具 FastMCP stdio Server（含多模态、官方 DRC 与回滚）
│   ├── parser/                            # 多段 DOCHEAD 日志流回放 + 官方层号映射
│   ├── geometry/                          # Shapely Spatial IR + STRtree + 顶/底层变换
│   ├── analyzers/                         # 6 大确定性空间原语（含跨层参考面/缝合过孔/电感/共享电容）
│   ├── renderer/                          # 整板渲染 + 4 套 VLM Set-of-Mark 诊断视图（含位号/焊盘/修复建议条）
│   ├── fixers/                            # 丝印避让求解器 + 全板零回退对比 / 快照回滚 / 差分归因校验
│   └── bridge/                            # doctor 自检 + setup-mcp 注册 + validate-source.js / lceda-pro DRC 桥接
├── benchmarks/
│   ├── fetch_samples.py                   # 一键稀疏拉取 3 份官方真实 .eprj3 工程
│   ├── run_benchmark.py                   # 3 真实板 + 26 用例 + 500 器件压测自动化评测脚本
│   ├── run_multi_model_eval.py            # 多模型厂商同一任务兼容性自动化评测脚本（含动态严格评分器）
│   └── results/                           # 自动生成的量化对比与多厂商实测报告 (MD + JSON)
└── tests/                                 # 55 项单元与真实板集成回归测试
```

---

## 十一、开源协议（License）

本项目采用 [MIT + No Capture License (MITNC-1.1)](LICENSE)（`SPDX-License-Identifier: LicenseRef-MITNC-1.1`，源码可用协议）：对所有非排除方（包括个人开发者、科研团队与正常商业企业）保持 MIT 级免费使用、修改、分发与商用权限，同时保留对不对称封闭抓取型 AI 实体的权利限制。完整条款见 [LICENSE](LICENSE)。
