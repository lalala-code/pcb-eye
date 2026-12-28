# pcb-eye (`lceda-spatial-eye`)

> 给所有 PCB Agent 装上“眼睛”的**空间感知与视觉审查引擎**（面向嘉立创EDA专业版 `.eprj3` 工程，提供 **CLI + MCP Server + Agent Skill**）

本项目面向 **嘉立创EDA「AI 驱动硬件开发工具生态热身赛」**（截止日期：**2027-02-12**），主攻 **工具生态赛道**，同时通过配套的 `pcb-visual-review` Skill 支持无缝组合进入 **AI Agent 赛道**。

---

## 一、解决什么痛点？

当前绝大多数 PCB AI Agent 只读取 `.eprj3` / `.epcb2` 的文本或坐标 JSON，存在两大天然盲区：

1. **纯文本坐标“空间盲”**：大模型很难仅靠 JSON 坐标准确判断高速信号是否跨参考层分割、去耦电容真实走线回路是否过长、丝印是否压焊盘/重叠，或附近哪里有可摆放器件的空位。
2. **直接喂整板图导致 VLM 视觉幻觉**：把一张高密度 4 层板全图直接塞给多模态大模型（VLM），分辨率与信噪比极低，极易漏报、误报。

**`pcb-eye` 的核心思路：零模型训练，确定性计算几何 + 视觉提示渲染（Visual Prompting / Set-of-Mark）+ 现成 VLM 零样本复核 + 安全写回闭环。**

- **0 训练成本 / 0 GPU 门槛 / 模型无关**：无需微调或下载权重，可直接接入 Claude Code、Cursor、QwenCode、Gemini / GPT / Qwen-VL 等任意 Agent 与 VLM。
- **100% 确定性空间测量**：直接基于 `.epcb2` 矢量图元做多边形布尔运算、R-Tree 空间检索和电气拓扑最短路。
- **专为 VLM 打造的诊断特写图**：自动按 ROI 裁切、提纯语义图层、叠加 `mm` 坐标刻度网格与 `#1/#2` 编号气泡，把精确 JSON 摘要与高对比度局部特写打包喂给 AI。
- **安全可回滚写回闭环**：支持丝印冲突自动避让重排（Dry-Run 对比图 → 人工确认 → 自动快照备份 → 追加合规 `ticket` → 调用官方校验脚本与 `lceda-pro` CLI 复验 DRC）。

---

## 二、整体架构（四层流水线）

```text
┌─────────────────────────────────────────────────────────────────────────┐
│  外部消费者：Claude Code / Cursor / QwenCode / 任意 VLM 审图 Agent / 人类CLI │
└───────────────────────────────▲───────────────────────▲─────────────────┘
                                │ MCP (stdio / HTTP)    │ CLI (JSON + PNG)
┌───────────────────────────────┴───────────────────────┴─────────────────┐
│  第 4 层：接口与协议层 (MCP Server + CLI + doctor 自检 + 审图 Skill 模板)   │
├─────────────────────────────────────────────────────────────────────────┤
│  第 3 层：VLM 视觉提示渲染器 (Visual Prompting / Set-of-Mark Renderer)    │
│   · ROI 智能裁切 · 语义图层提纯 · mm 坐标网格 · 高亮编号气泡 (#1,#2)        │
├─────────────────────────────────────────────────────────────────────────┤
│  第 2 层：确定性空间引擎 (Spatial Engine)         │  安全写回与闭环层      │
│   · R-Tree 空间索引 (Shapely STRtree)            │  · Dry-Run 差异预览    │
│   · 铜皮扣减与拓扑图 (NetworkX)                  │  · 丝印自动避让求解器  │
│   · 6 大核心空间原语 (跨分割/回路/丝印/拥塞/空位) │  · 快照回滚 + 官方校验 │
├─────────────────────────────────────────────────────────────────────────┤
│  第 1 层：.eprj3 数据解析与校验层 (Parser + Unified Spatial IR)           │
│   · .epcb2 / .esch2 日志流回放 (按 ticket 去重合并)                       │
│   · 局部封装 → 全局坐标系变换 (旋转/底层镜像，统一 mil ↔ mm)              │
│   · 联动 lceda-pro CLI (官方 DRC / 工程校验) & 官方 validate-source.js    │
└─────────────────────────────────────────────────────────────────────────┘
```

详细技术设计与 6 周冲刺排期见 [docs/architecture.md](docs/architecture.md)，赛事调研与方向选型记录见 [docs/contest-background.md](docs/contest-background.md)。

---

## 三、核心能力规划

### 1. 六大确定性空间原语

| 优先级 | 空间原语 | 说明 |
| :--- | :--- | :--- |
| **P0** | `inspect_board_summary` | 板级空间体检总览：尺寸、层数、器件/过孔密度、铺铜率、嘉立创 `10×10cm` 免费边界与工艺风险概览 |
| **P0** | `audit_silkscreen` + `fix_silkscreen` | 丝印压焊盘/开窗/板边/重叠检测 + 启发式自动避让重排写回与前后对比图 |
| **P0** | `check_return_path` | 高速/差分/时钟网络跨分割检测（相邻参考层铺铜扣减与缝隙长度计算） |
| **P0** | `check_decoupling_loops` | 去耦电容真实电气回路分析（基于实际走线/过孔拓扑的最短路长度与过孔数） |
| **P1** | `query_region` / `find_free_space` | R-Tree 局部近邻查询与最大空白矩形（MER）空位推荐 |
| **P1** | `analyze_congestion_and_edge` | 走线/过孔拥塞热力图 & 距板边/V-Cut 过近的脆性器件检测 |

### 2. 四套 VLM 视觉提示视图预设（Presets）

- `silkscreen_audit`：黑底 + 灰焊盘 + 亮白正常丝印 + 亮红冲突丝印 + 淡黄器件外框
- `return_path_audit`：亮红目标高速线 + 半透明青色参考层铜皮 + 亮黄斜线高亮跨分割缝隙
- `power_loop_audit`：橙色 IC 电源脚 + 绿色去耦电容 + 粗紫线实际最短回路 + 距离标注
- `congestion_map`：板框轮廓 + 红黄蓝拥塞热力图 + 热点编号 `#1/#2/#3`

### 3. CLI 命令与 MCP Tools

#### CLI 命令

```bash
pcb-eye doctor                                        # 环境与工具链自检（Python/依赖/Node/lceda-pro/validator）
pcb-eye inspect <project.eprj3|board.epcb2> --json    # 解析 .eprj3 / .epcb2 多段日志流并输出结构摘要
pcb-eye validate <board.epcb2> --doc PCB --json       # 调用官方 validate-source.js 做整文件结构/引用/Schema 校验
pcb-eye audit <project.eprj3> --all --out ./report/ --render-top 3  # 全量 P0 空间体检 + 自动渲染 Top 缺陷 Set-of-Mark 特写
pcb-eye render <project.eprj3> --preset return_path_audit --finding RET-001 --out crop.png  # 渲染整板视图或 4 套 VLM 诊断特写（带 mm 网格与 #1 锚点）
pcb-eye fix-silkscreen <project.eprj3> --dry-run --diff-out diff.png  # 预览丝印重排前后拼接对比图 + 差分官方校验
pcb-eye fix-silkscreen <project.eprj3> --apply                        # 安全写回 + 自动快照备份 + 官方校验护栏
pcb-eye rollback <project.eprj3>                                      # 一键回滚到上次修改前快照（SHA-256 校验）
pcb-eye query <project.eprj3> --x 50 --y -35 --radius 8               # R-Tree 局部近邻空间感知
pcb-eye free-space <project.eprj3> --width 4 --height 3 --layer top   # 最大空白矩形（MER）空位搜索
pcb-eye mcp                                                           # 启动 stdio MCP Server（全部 8/8 工具已就绪）
```

#### MCP Tools（8 个原子接口）

1. `pcb_load_summary(project_path)`
2. `pcb_audit_silkscreen(project_path, layer="both")`
3. `pcb_audit_return_path(project_path, net_patterns=...)`
4. `pcb_audit_decoupling(project_path, max_loop_mm=8.0)`
5. `pcb_audit_board_edge_and_congestion(project_path, edge_clearance_mm=1.0)`
6. `pcb_query_spatial_context(...)` / `pcb_find_free_space(...)`
7. `pcb_render_diagnostic_view(project_path, preset, ...)`
8. `pcb_fix_silkscreen(project_path, mode="dry_run"|"apply", confirm_token=...)`

配套 Agent 审查流程说明见 [skills/pcb-visual-review/SKILL.md](skills/pcb-visual-review/SKILL.md)。

---

## 四、快速开始

### 环境要求

- Python `>= 3.10`（推荐使用 `uv` 管理虚拟环境）
- Node.js `>= 18`（可选，用于联动官方 `easyeda-format-skill` 的 `validate-source.js`）
- 嘉立创EDA专业版客户端 `>= V4.1.70`（可选，用于联动 `lceda-pro` CLI 跑 DRC 复验）

### 安装与自检

```bash
# 推荐：使用 uv 创建虚拟环境并安装全部依赖
uv sync --extra dev

# 可选（推荐）：拉取官方格式校验器（零依赖，供 validate 与写回护栏使用）
git clone --depth 1 https://github.com/easyeda/easyeda-format-skill.git vendor/easyeda-format-skill

# 运行环境自检
uv run pcb-eye doctor

# 对任意 .eprj3 工程目录或 .epcb2 文件执行解析与校验
uv run pcb-eye inspect path/to/your_project --probe --json
uv run pcb-eye validate path/to/your_project/pcb/PCB1.epcb2 --doc PCB

# 运行单元测试（含官方 validate-source.js 集成测试）
uv run pytest
```

> 在尚未联网安装第三方依赖时，也可以直接使用系统 Python 零依赖运行当前阶段的 `doctor`、`inspect` PoC 解析与测试：
> ```bash
> $env:PYTHONPATH="src"; python -m pcb_eye doctor
> $env:PYTHONPATH="src"; python -m pytest
> ```

---

## 五、目标验收表（赛事追踪）

| 编号 | 验收项 | 验收标准 | 计划周期 | 当前状态 |
| :--- | :--- | :--- | :--- | :--- |
| AC-01 | 环境自检与工程脚手架 | `pcb-eye doctor` 可准确检测 Python、依赖库、Node、`lceda-pro` 与官方校验脚本状态；仓库结构与测试可复现 | Week 1 | ✅ 已完成（含官方 `validate-source.js` 集成） |
| AC-02 | `.eprj3` / `.epcb2` 解析与几何还原 | 正确回放 `ticket` 日志流，完成局部封装到全局坐标变换（含旋转/底层镜像），渲染对比与嘉立创EDA界面一致 | Week 1 | ✅ 已完成（Shapely IR + `STRtree` + 3 份真实板渲染实证） |
| AC-03 | P0 空间原语（总览/丝印/跨分割/去耦回路） | 4 项 P0 确定性分析均输出结构化 JSON，支持 300+ 器件大板秒级执行 | Week 2 | ✅ 已完成（4 大原语 + CLI `audit` + 4 个 MCP 工具已上线，295 器件 4 层板全量审计 ~2.7s） |
| AC-04 | VLM 视觉提示渲染器 + MCP 联调 | 支持 4 套预设视图与 Set-of-Mark 坐标网格标注；通过 FastMCP 接入主流 AI 客户端实测看图审板 | Week 3 | ✅ 已完成（4 套 VLM 诊断视图 + `#1/#2` 编号网格 + 前后拼接器 + MCP `ImageContent` 实测通过） |
| AC-05 | 丝印自动避让写回 + 安全护栏闭环 | 支持 `--dry-run` 拼接对比图、`--apply` 自动快照、官方 `validate-source.js` 校验、`rollback` 一键回滚及嘉立创EDA打开过 DRC | Week 4 | ✅ 已完成（真实 4 层板 16 处冲突一键修复 + 官方差分校验 `delta=0` + SHA-256 回滚） |
| AC-06 | P1 空间原语（近邻/空位/拥塞/板边） | 输出拥塞热力图、板边高危器件清单及可用空位推荐坐标 | Week 4 | ✅ 已完成（`query` / `free-space` / `edge_congestion` + 8/8 MCP 工具全部上线） |
| AC-07 | Benchmark 量化评测（≥3 真实工程） | 在 ≥3 个真实 `.eprj3` 工程及 15~20 个缺陷用例上完成「裸 VLM 全图」vs「接入 `pcb-eye`」对比报告 | Week 5 | ✅ 已完成（3 块真实官方板 + 20 用例 **100% Recall / 0% FPR / 0.000mm 误差** + 500 器件 4L 1.13s 压测，详见 [benchmark_report.md](benchmarks/results/benchmark_report.md)） |
| AC-08 | 交付文档与实机演示视频 | 补齐完整复现指南、失败处理记录、目标验收结果与 3 分钟真机实操演示视频 | Week 6 | ⬜ 待开发 |

---

## 六、项目目录结构

```text
jlcaitool/
├── pyproject.toml
├── README.md
├── docs/
│   ├── architecture.md          # 架构细化、数据格式规范与 6 周排期
│   └── contest-background.md    # 赛事规则要点、方向对比与选型说明
├── skills/
│   └── pcb-visual-review/
│       └── SKILL.md             # 面向 AI Agent 的 PCB 视觉审查闭环 Skill
├── src/pcb_eye/
│   ├── cli.py                   # CLI 入口
│   ├── mcp_server.py            # FastMCP Server 定义
│   ├── parser/                  # .eprj3 & .epcb2 日志流解析与坐标建模
│   ├── geometry/                # Shapely 几何建模 + STRtree + 铺铜扣减 + 拓扑图
│   ├── analyzers/               # 6 大空间分析原语
│   ├── renderer/                # VLM 视觉提示渲染器 (Visual Prompting / Set-of-Mark)
│   ├── fixers/                  # 丝印避让求解器 + 安全写回/快照回滚
│   └── bridge/                  # 环境自检、lceda-pro CLI 与官方校验器封装
├── benchmarks/                  # 真实/埋雷 .eprj3 测试工程与对比评测脚本
└── tests/                       # 单元测试
```
