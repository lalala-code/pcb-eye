# `pcb-eye` 3 分钟真机实操演示脚本（赛事录屏 / 路演指南）

本脚本面向 **嘉立创EDA「AI 驱动硬件开发工具生态热身赛」** 最终提交视频（建议时长 **2 分 45 秒 – 3 分钟**，1080p 录屏），全程使用真实官方 `.eprj3` 工程实时运行，**无任何静态 Mock**。

---

## 录前 1 分钟准备

```powershell
# 1. 确认环境与 3 份官方真实工程均已就绪
uv run pcb-eye doctor
uv run python benchmarks/fetch_samples.py

# 2. （可选）先干跑一遍自动化演示脚本，确认输出路径无报错
powershell -ExecutionPolicy Bypass -File scripts/run_demo.ps1
```

建议同屏布置：左侧终端（放大字号至 14–16pt），右侧图片预览器（或 Cursor / Claude Code 对话窗）用于实时展示生成的 PNG 诊断特写与对比图。

---

## 分段节奏与口播提纲（总计 3:00）

### 第 1 幕（0:00 – 0:25）：痛点直击与环境自检

- **画面操作**：执行环境自检与 4 层板 `.epcb2` 体积展示：
  ```powershell
  uv run pcb-eye doctor
  uv run pcb-eye inspect benchmarks/samples/case-03-rev3-4layer --probe
  ```
- **口播要点**：
  > 「大家好，这是 **pcb-eye** —— 一个给所有 PCB AI Agent 装上“眼睛”的**零训练空间感知与视觉审查引擎**。现在主流 PCB Agent 直接读 `.epcb2` 文本会有上百万 Token、根本塞不进上下文；直接喂整板图给 VLM，内层参考平面 100% 被遮挡，小过孔、丝印压焊盘只有几个像素，模型极易幻觉。`pcb-eye` 不训练任何模型、无需 GPU，把**确定性计算几何**与 **Set-of-Mark 视觉提示渲染** 封装为 **13 命令 CLI + 10 个原子 MCP 工具**。」

---

### 第 2 幕（0:25 – 1:10）：真实 4 层板秒级全量体检 + Set-of-Mark 诊断特写

- **画面操作**：对真实 295 器件 4 层板运行全量 P0+P1 体检并自动出图，再展示 2 层 RA6E2 MCU 板的假近去耦电容：
  ```powershell
  uv run pcb-eye audit benchmarks/samples/case-03-rev3-4layer --all --out out/demo_audit --render-top 3
  uv run pcb-eye render benchmarks/samples/case-02-ra6e2-mcu --preset power_loop_audit --finding DEC-001 --out out/demo_audit/ra6e2_decoupling.png
  ```
- **切换右侧展示 3 张实时生成的特写图**：
  1. `return_path_audit`（[case03-return-path-audit.png](images/case03-return-path-audit.png)）：高亮 **Inner1 参考铜皮 + 顶层 `USB_DM` 走线 + 亮黄斜线跨孔洞 2.53 mm（`#1`）**，同图直接标出 `USB_DP`/`USB_DM` 换层过孔切换 `GND->5V` 参考平面缺连通桥接电容（`#2/#3`）、器件位号上下文与底部金色修复建议条。
  2. `power_loop_audit`（[case02-power-loop-audit.png](images/case02-power-loop-audit.png)）：展示 RA6E2 真板上的“假近真远”去耦陷阱 —— `U1.42 -> C7` 肉眼直线仅 `0.88 mm`，但避铜皮空洞测地线实测真实绕行回路长达 **`16.83 mm (~14.1 nH)`**（`0.0000 mm` 悬空穿空洞，默认视野完整包络全部回路）；同时可在 4 层板上展示绕空洞后新挖出的 `U5.8 -> C16`（`9.84 mm`）隐藏隐患。
  3. `congestion_map`（[case03-congestion-map.png](images/case03-congestion-map.png)）：展示全板布线拥堵热力图与 Top 5 拥塞热点。
- **口播要点**：
  > 「295 器件、2475 条走线的 4 层板，全量解析加 6 大空间原语体检只需 **2 秒出头**，输出文本相比原文件压缩 **99.1%**。传统 DRC 查不出的内层跨分割、换层缺连通桥接电容、绕铜皮空洞的隐藏长去耦回路，都被精准量化到 `0.001 mm` 并裁切成 3 倍以上放大的高对比度特写交给任意 VLM 复核。」

---

### 第 3 幕（1:10 – 1:40）：P1 空间近邻感知 & 最大空白矩形找空位

- **画面操作**：在真实 4 层板上执行局部 R-Tree 近邻感知与 MER 空位搜索：
  ```powershell
  uv run pcb-eye query benchmarks/samples/case-03-rev3-4layer --x 50 --y -35 --radius 8
  uv run pcb-eye free-space benchmarks/samples/case-03-rev3-4layer --width 5 --height 4 --layer top
  ```
- **口播要点**：
  > 「面向布局与改版 Agent，`pcb-eye` 还提供毫秒级 R-Tree 邻域感知，以及基于最大空白矩形（MER）算法的无碰撞放器件空位搜索，直接返回经 Shapely 验证零重叠的精确 `mm` 坐标。」

---

### 第 4 幕（1:40 – 2:30）：丝印冲突自动避让 + 官方差分校验 + 一键 SHA-256 回滚（高潮闭环）

- **画面操作**：在临时副本上完整演示「Dry-Run 预览对比图 → Apply 安全写回 + 官方 `validate-source.js` 校验 → 一键 Rollback 哈希复原」：
  ```powershell
  # 在隔离副本上执行，不污染基准样本
  powershell -ExecutionPolicy Bypass -File scripts/run_demo.ps1 -OnlyWriteback
  ```
- **切换右侧展示前后拼接对比图**（[case03-silkscreen-before-after.png](images/case03-silkscreen-before-after.png)）：
  - 左图：`BEFORE (16 conflicts)` — 亮红标出 16 处压过孔丝印（含中文丝印 `>_ AI 画板`）。
  - 右图：`AFTER (0 conflicts)` — 16 处冲突全部归零，字标紧贴父器件、0 重叠、0 出界。
  - 终端高亮：`validator: PASSED (before_err=81, after_err=81, delta=0)` 与 `rollback: rolled_back (SHA-256 EXACT MATCH)`。
  - **（强烈推荐加分镜头）**：本机已装嘉立创EDA专业版 `>= V4.1.70` 时，在回滚前顺手执行一次 `uv run pcb-eye drc out/demo/sandbox_case03`，展示真实嘉立创EDA无头打开写回后的 `.eprj3` 并跑官方 `eda.pcb_Drc.checkDetailed`，确认 **新增 DRC 违规 = 0**！
- **口播要点**：
  > 「写回修改我们绝不盲改：第一步 Dry-Run 生成左右拼接对比图和确认令牌；第二步确认写回时自动打快照、严格写入 `PCB` 区段末尾递增 `ticket`，并同时通过嘉立创官方 `validate-source.js` 差分校验与本机嘉立创EDA `4.1.140` 无头官方 DRC 复验，确保新增报错为 0；第三步支持一键 `rollback` 按 SHA-256 逐字节完美还原。」

---

### 第 5 幕（2:30 – 3:00）：量化 Benchmark 与 MCP 生态接入收尾

- **画面操作**：展示 [benchmarks/results/benchmark_report.md](../benchmarks/results/benchmark_report.md) 关键结论表，或在 Claude Code / Cursor 中展示 `pcb-eye mcp` 已注册的 10 个工具与 [SKILL.md](../skills/pcb-visual-review/SKILL.md)。
- **口播要点**：
  > 「我们在 3 份官方真实工程与 **26 项 Ground-Truth 用例**上完成实测：缺陷检出率 **Recall 100% / 漏报率 FNR 0%**、阴性对照误报率 **FPR 0%**、坐标定位误差均值 **0.000 mm**；500 器件 4 层压测板端到端仅 **1.42 秒**、峰值内存 **12.7 MB**，并在 38MB 千器件 PC 主板与 **DeepSeek / Qwen / Qwen-VL / MiniMax / OpenAI** 等 4 大全球厂商 5 款模型上全部实测通过。通过内置 `pcb-eye setup-mcp` 一行命令即可安全接入 Cursor、Codex、Claude Code 等任意 MCP 客户端。欢迎试用 `pcb-eye`，谢谢大家！」
