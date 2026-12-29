# `pcb-eye` 量化基准评测报告（AC-07）

> 本报告由 [`benchmarks/run_benchmark.py`](../run_benchmark.py) 自动生成，所有数值均来自真实官方 `.eprj3` 工程与确定性评测用例实测，不含任何估算或人工编造的 VLM 分数。

## 1. 核心评测结论总览

| 核心指标 | 裸文本 / 裸 VLM 全板直看（物理/上下文瓶颈） | 接入 `pcb-eye` 引擎（确定性实测） | 对比与工程价值 |
| :--- | :---: | :---: | :--- |
| 26 用例缺陷检出率（Recall / 漏报率 FNR） | 不可靠（7/18 内层/底层缺陷在顶视图 **100% 物理遮挡**；10/18 缺陷 <14px ViT Patch 或被遮挡） | **Recall 100.0% / FNR 0.0%**（TP=20 / FN=0） | 直接基于 `.epcb2` 矢量图元做 Shapely 布尔 + NetworkX 拓扑测量，彻底消除遮挡与像素盲区 |
| 误报率（FPR，6 项阴性对照） | 高（视觉误判“假近真远”电容与电源网） | **0.0%**（FP=0 / TN=6） | 严格区分 `USB_DP` 与 `USB_VBUS`、真近 vs 假近回路、真连通 vs 悬空桥接电容 |
| 空间坐标定位精度（mm） | 仅能粗估区域，无精确坐标 | **均值 0.000 mm**（最大 0.001 mm） | 直接返回精确 `(x, y) mm` 与 ROI 框，精确到丝印/焊盘/过孔级 |
| 局部特征有效光学分辨率 | 4 层板全图约 `13.7 px/mm` | ROI 诊断特写平均提升 **3.27×** | 自动裁切缺陷 ROI + 叠加 `mm` 网格与 `#1/#2` Set-of-Mark 锚点 |
| 4 层板输入 Token 消耗 | 直喂 `.epcb2` 约 **1,248,341 tokens**（超出主流上下文上限） | 结构化摘要 + 1 张 1024px 诊断图 ≈ **11,797 tokens** | **文本 Token 压缩 99.12%**（约 100× 级降本） |
| 丝印冲突自动避让（真实 4 层板） | N/A（仅能给文字建议，无法写回） | **`16 -> 0` 冲突**（100% 消除） | 启发式极坐标 + 旋转重排 + Before/After 拼接对比图 |
| 写回差分校验 & SHA-256 回滚 | N/A | **100.0% 通过**（官方 `validate-source.js` `delta=0`） | 严格写入 `PCB` 区段末尾 + 自动快照 + 逐字节哈希回滚 |

## 2. 三份官方真实 `.eprj3` 工程实测基线

| 工程名称 | 层数 | 器件/焊盘/走线/过孔 | `.epcb2` 体积 / 行数 | 全量审计耗时 | 峰值内存 | 文本 Token 压缩 | TopSilk 自动修复 | 官方差分校验 & 回滚 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `case-01-eprj3-example` | 2L | 12 / 25 / 2 / 0 | 129.5 KB / 565 行 | **69.1 ms** | 1.14 MB | 95.14% | `0 -> 0` | PASS (`delta=0`) / EXACT |
| `case-02-ra6e2-mcu` | 2L | 35 / 164 / 677 / 113 | 2185.9 KB / 5,920 行 | **1900.0 ms** | 19.76 MB | 98.41% | `1 -> 0` | PASS (`delta=0`) / EXACT |
| `case-03-rev3-4layer` | 4L | 295 / 719 / 2475 / 380 | 4907.0 KB / 28,631 行 | **3627.2 ms** | 41.56 MB | 99.12% | `16 -> 0` | PASS (`delta=0`) / EXACT |

## 3. 26 项 Ground-Truth 缺陷与阴性对照用例明细

| 用例编号 | 类别 | 来源板卡 | 预期 | 检出 | 结果 | 定位误差 (mm) | 裸全板图特征像素 vs ROI 特写像素 | 裸 VLM 盲区分析 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `BENCH-SILK-01` | `silkscreen` | case-01-eprj3-example (mutated) | 正例 | 检出 | **PASS** | 0.000 | `14.5px` vs `45.2px` | Small overlap (<14px patch on dense boards) obscured by copper/silk clutter |
| `BENCH-SILK-02` | `silkscreen` | case-02-ra6e2-mcu (mutated) | 正例 | 检出 | **PASS** | 0.000 | `8.5px` vs `37.7px` | 0.5mm via is <10px wide in full-board view; sub-patch for ViT |
| `BENCH-SILK-03` | `silkscreen` | case-02-ra6e2-mcu (mutated) | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `45.2px` | Bottom-layer defect invisible in standard Top-view board image |
| `BENCH-SILK-04` | `silkscreen` | case-01-eprj3-example (mutated) | 正例 | 检出 | **PASS** | 0.001 | `29.0px` vs `90.4px` | Overlapping 1mm characters blur together on full-board screenshots |
| `BENCH-SILK-05` | `silkscreen` | case-01-eprj3-example (mutated) | 正例 | 检出 | **PASS** | 0.000 | `24.1px` vs `64.6px` | Sub-millimeter outline clipping easily missed without crisp boundary mask |
| `BENCH-SILK-06` | `silkscreen` | synthetic-clean-2L | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-RET-01` | `return_path` | synthetic-4L-split | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `172.3px` | Inner1 reference plane split is 100% occluded on Top-view board image |
| `BENCH-RET-02` | `return_path` | synthetic-4L-void | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `459.2px` | Inner1 copper pour void is invisible without dedicated layer extraction |
| `BENCH-RET-03` | `return_path` | case-03-rev3-4layer (real defect) | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `227.1px` | Real 4L Inner1 void 100% hidden under Top soldermask/copper |
| `BENCH-RET-04` | `return_path` | synthetic-4L-clean | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-RET-05` | `return_path` | synthetic-4L-power-filter | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-DEC-01` | `decoupling` | case-02-ra6e2-mcu (real defect) | 正例 | 检出 | **PASS** | 0.000 | `14.9px` vs `67.9px` | Looks visually adjacent (<0.9mm); only void-avoiding copper graph proves 16.8mm detour |
| `BENCH-DEC-02` | `decoupling` | synthetic-2L-detour | 正例 | 检出 | **PASS** | 0.000 | `301.3px` vs `510.3px` | VLM cannot trace exact copper net length across vias/pours |
| `BENCH-DEC-03` | `decoupling` | synthetic-2L-nocap | 正例 | 检出 | **PASS** | 0.000 | `29.7px` vs `75.3px` | Absent net-level capacitor cannot be confirmed from unlabeled board image |
| `BENCH-DEC-04` | `decoupling` | synthetic-2L-clean | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-EDGE-01` | `edge_congestion` | synthetic-2L-edge | 正例 | 检出 | **PASS** | 0.000 | `11.3px` vs `28.6px` | 0.38mm edge clearance cannot be reliably gauged without mm rulers |
| `BENCH-DFM-01` | `summary_dfm` | synthetic-2L-via | 正例 | 检出 | **PASS** | 0.000 | `4.4px` vs `13.6px` | 0.15mm vs 0.30mm drill hole difference is ~4px; impossible to judge visually |
| `BENCH-EDGE-03` | `edge_congestion` | synthetic-2L-clean | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-FREE-01` | `free_space` | case-03-rev3-4layer (real 4L) | 正例 | 检出 | **PASS** | 0.000 | - | VLM cannot guarantee zero-overlap mm placement coordinates on dense 295-part board |
| `BENCH-FIX-01` | `closed_loop_fix` | case-03-rev3-4layer (real 4L) | 正例 | 检出 | **PASS** | 0.000 | - | Naive VLM has no safe writeback, ticket sequencing, validator guardrail, or rollback |
| `BENCH-RET-06` | `return_path` | synthetic-4L-unconnected-cap | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `54.2px` | Nearby cap looks placed on Top; only inner-plane copper connectivity reveals it is floating |
| `BENCH-RET-07` | `return_path` | synthetic-4L-connected-cap | 阴性对照 | 无告警 | **PASS** | - | - | - |
| `BENCH-DEC-05` | `decoupling` | synthetic-2L-void-geodesic | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `191.3px` | Bottom GND slot is occluded in Top view; straight Euclidean approximation underestimates detour |
| `BENCH-DEC-06` | `decoupling` | synthetic-2L-shared-cap | 正例 | 检出 | **PASS** | 0.000 | `29.6px` vs `75.3px` | Shared bypass topology across multiple ICs requires net-graph assignment rather than visual proximity |
| `BENCH-RET-08` | `return_path` | synthetic-4L-isolated-island | 正例 | 检出 | **PASS** | 0.000 | 遮挡(0px) vs `80.5px` | Inner1 copper slot isolating the bridging cap's GND island is 100% occluded from Top view |
| `BENCH-DEC-07` | `decoupling` | synthetic-2L-open-gnd | 正例 | 检出 | **PASS** | 0.000 | `75.3px` vs `191.3px` | Nearby bypass cap with unrouted ground looks adjacent in Top view; requires copper-graph check |

## 4. 500 器件 4 层大板压测 & 边缘容错测试

- **500 器件 4 层板压测**（`120×90 mm`，500 器件 / 1050 焊盘 / 2500 走线 / 400 过孔，5,470 行）：
  - 解析：`50.5 ms` | 空间 IR 构建：`392.6 ms` | 全量 P0+P1 审计：`877.7 ms` | 1024px 渲染：`199.4 ms`
  - 端到端总耗时：**`1520.2 ms`**，Python 峰值堆内存：**`12.41 MB`**（满足 AC-03 300+ 器件秒级响应与低内存目标）。
- **畸形与退化工程容错测试**（空板 `empty_board`、夹杂坏行的 `malformed_mixed`、无板框 `no_outline_only_tracks`）：
  - `empty_board`：捕获畸形行 `0` 行，全链路（解析→审计→近邻/空位→5套渲染→Dry-Run 修复）**0 崩溃**（`fixer_status=dry_run_ready`）。
  - `malformed_mixed`：捕获畸形行 `2` 行，全链路（解析→审计→近邻/空位→5套渲染→Dry-Run 修复）**0 崩溃**（`fixer_status=dry_run_ready`）。
  - `no_outline_only_tracks`：捕获畸形行 `0` 行，全链路（解析→审计→近邻/空位→5套渲染→Dry-Run 修复）**0 崩溃**（`fixer_status=dry_run_ready`）。

## 5. 一键复现命令

```bash
uv run python benchmarks/fetch_samples.py
uv run python benchmarks/run_benchmark.py --out benchmarks/results
```
