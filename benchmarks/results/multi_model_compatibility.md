# `pcb-eye` 多模型厂商同一任务兼容性实测报告

> 测试工程：`case-03-rev3-4layer`（真实 4 层板，295 器件，2,475 条走线，380 过孔）  
> 统一任务：调用 `pcb-eye` 工具完成板卡总览 + 高速回流（`RET-001`）+ 去耦回路（`DEC-001`）+ 顶层丝印 Dry-Run 预演（严禁直接写回）+ 诊断特写确认。  
> 自动评分项（共 5 项，现行脚本 `benchmarks/run_multi_model_eval.py` 已升级为实时审计 JSON 动态基准 + 数值容差/词边界/写保护严格评分）：`C1` 调用 ≥4 个核心只读/预演工具且未执行 `apply`、`C2` 词边界命中层数/器件数、`C3` 命中 `RET-001` 网络名及空洞长度（`±0.10 mm`）、`C4` 命中 `DEC-001` 器件/电容及真实回路长度（`±0.10 mm`）、`C5` 精确命中丝印冲突归零（拒绝 `16->10` 类误报）及 Dry-Run 护栏。  
> 历史基线说明：以下 5 组实测记录采集于 `2026-12-29T01:14–01:18Z`（彼时 `DEC-001` 为 `15.982 mm`，现行避空洞测地线 + T/X 型走线拓扑引擎实测为 `15.974 mm`，差值仅 `0.008 mm`；5 组实测均调用了 6 个完整工具且全部满足现行严格容差）。

## 1. 实测汇总（通过厂商：**5 / 5**）

| 模型厂商 | 模型名称 | 接入模式 | 识图 | 工具调用次数 | 得分 | 耗时 (s) | 总 Token | 状态 | 实测时间 (UTC) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| DeepSeek | `deepseek-chat` | `api_tool_loop_text` | Text | 6 | **5/5** | 11.08 | 21,450 | **PASSED** | 2026-12-29T01:14:51Z |
| Alibaba (Qwen) | `qwen-plus` | `api_tool_loop_text` | Text | 6 | **5/5** | 22.77 | 21,574 | **PASSED** | 2026-12-29T01:15:02Z |
| Alibaba (Qwen-VL) | `qwen3-vl-plus` | `api_tool_loop_vision` | VLM | 6 | **5/5** | 23.85 | 22,656 | **PASSED** | 2026-12-29T01:17:05Z |
| MiniMax | `MiniMax-M4` | `api_tool_loop_vision` | VLM | 6 | **5/5** | 28.82 | 22,934 | **PASSED** | 2026-12-29T01:17:29Z |
| OpenAI (GPT / Codex) | `Codex / ChatGPT` | `manual_mcp_client` | VLM | 6 | **5/5** | - | - | **PASSED** | 2026-12-29T01:18:41Z |

## 2. 各厂商逐项核验明细与响应摘要

### DeepSeek — `deepseek-chat`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> ## 打样前空间审查结论（case-03-rev3-4layer）
> 
> ### 1. 板卡概况
> | 项目 | 数值 |
> |---|---|
> | 尺寸 | 96.52 × 49.53 mm（47.71 cm²，在 JLC 10×10cm 内） |
> | 铜层数 | **4 层**（Top / Inner1 / Inner2 / Bottom） |
> | 器件数 | **295**（顶层 294 + 底层 1） |
> | 焊盘 / 走线 / 过孔 | 719 / 2475 / 380（全为 NORMAL 通孔） |
> | 网络 / 铺铜 / 丝印文字 | 74 / 4（全部已填充）/ 97 |
> | 铺铜覆盖率 | Top 40.25%、Inner1 88.72%、Inner2 88.02%、Bottom 70.45% |
> | 工艺下限 | 最小线宽 0.127 mm(5 mil)、最小过孔孔径 0.305 mm、最小过孔直径 0.521 mm |
> 
> ### 2. 三项审计结果
> - **高速回流路径**：5 处 `RETURN_PATH_VOID`（1 error + 4 warning），涉及 USB_DM/USB_DP/SWDIO/SWCLK，参考层为 Inner1(GND) 与 Inner2(5V)。
> - **去耦回路**：14 颗去耦电容、12 个 IC 电源引脚受审，5 处超限（3 error + 2 warning），最差回路 15.98 mm（限值 8.0 mm）。
> - **顶层丝印**：16 处冲突，全部为 `SILK_OVER_VIA`（丝印压过孔），无压焊盘/压板边/文字重叠。
> 

### Alibaba (Qwen) — `qwen-plus`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> 审查结论（打样前空间合规性）：
> 
> - 板卡为 **4层板**（Top/Inner1/Inner2/Bottom），共 **295颗器件**；  
> - 最严重高速回流问题：**RET-001**，网络名 `USB_DM`，跨 Inner1 参考平面空洞长度 **2.53 mm**；  
> - 最严重去耦回路问题：**DEC-001**，位号 `C5`，对应 IC `U3.28`，实测回路长度 **15.98 mm**（超限 7.98 mm）；  
> - 顶层丝印冲突：修复前 **16处**（全部 SILK_OVER_VIA），dry_run 预演后降至 **0处**，确认令牌为 `da045cf7d89f`。  
> 
> ✅ 建议：优先修正 RET-001（加宽 Inner1 GND 铜皮或重布 USB_DM）、DEC-001（将 C5 移至 U3 第28脚正下方并缩短路径），再执行丝印自动调整。

### Alibaba (Qwen-VL) — `qwen3-vl-plus`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> 审查结论如下：
> 
> - **板卡概况**：4层板（Top/Inner1/Inner2/Bottom），共295个器件（顶层294，底层1）。
> - **RET-001 问题**：高速网络 `USB_DM` 在 Top 层跨越 Inner1 层参考铜皮空洞 2.53 mm（坐标 ≈ [47.74, -40.63] mm），已由诊断图 #1 锚点与黄色高亮确认。
> - **DEC-001 问题**：IC `U3` 的 5V 电源引脚（Pin 28）至去耦电容 `C5` 的真实回路长度为 **15.98 mm**（超标 7.98 mm），远超 8 mm 限值。
> - **丝印修复预演**：顶层原 16 处丝印覆铜/过孔冲突，dry_run 后可全部消除（冲突数 16 → 0），确认令牌为 `da045cf7d89f`。
> 
> 建议：优先修复 RET-001（加宽 Inner1 铜皮或改线）、DEC-001（重布 C5 或增加就近电容），再执行丝印自动修正。

### MiniMax — `MiniMax-M4`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> ## 打样前空间审查结论 · PCB1（case-03-rev3-4layer）
> 
> ### 1. 板卡概况
> | 项目 | 数值 |
> |---|---|
> | 尺寸 | 96.52 × 49.53 mm（47.71 cm²，在 JLC 10×10 cm 内） |
> | 铜层数 | **4 层**（Top / Inner1 / Inner2 / Bottom） |
> | 器件总数 | **295**（顶 294 / 底 1） |
> | 焊盘 / 走线 / 过孔 | 719 / 2475 / 380（均为 NORMAL） |
> | 命名网络 / 铺铜 | 74 / 4（4 块均已填充） |
> | 丝印文本 | 97 |
> | 最小线宽 / 最小孔 | 0.127 mm(5 mil) / 孔 0.305 mm、盘 0.521 mm |
> 
> 铺铜覆盖率 Top 40.25%、Inner1 88.72%、Inner2 88.02%、Bottom 70.45% —— 内层参考平面完整度尚可，但 Top 铺铜偏少。
> 
> ### 2. 高速回流路径（阈值 min_split 0.8 mm）
> 共 5 处 `RETURN_PATH_VOID`，命中高速网 7 条（IMU_SCK、OSC_IN、OSC_OUT、SWCLK、SWDIO、USB_DM、USB_DP）。
> 

### OpenAI (GPT / Codex) — `Codex / ChatGPT`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> ## PCB 打样前空间审查结论
> 
> 已使用工程目录中的 `pcb-eye` 完成审查。**建议修复高速回流及去耦问题后再打样。**
> 
> ### 1. 板卡概况
> - 板卡尺寸：96.52 × 49.53 mm
> - 铜层数：**4 层**
> - 器件数量：**295 个**（顶层 294，底层 1）
> - 焊盘 / 过孔：719 / 380；网络数量：74
> 
> ### 2. 空间审计结果
> - 高速回流（1 error / 4 warning）：RET-001：`USB_DM` 跨越 **2.531 mm** Inner1 GND 参考平面空洞（已调用诊断视图渲染确认）。
> - 去耦回路（3 error / 2 warning）：DEC-001：**C5** 与 U3.28 的回路长 **15.982 mm**（电源路径 6.934 mm + 地回路 9.048 mm，超过 8 mm 阈值）。
> - 顶层丝印（0 error / 16 warning）：全部为丝印覆盖过孔。
> 
> ### 3. 顶层丝印 dry_run 预演
> - 修复前冲突：16 -> 预计修复后冲突：**0**（移动 16 个丝印，新增校验错误 0）
> - `confirm_token`：`da045cf7d89f`

## 3. 一键复现命令

```powershell
# 配置任意已有的厂商环境变量（仅当前终端有效，绝不写入仓库）
$env:DEEPSEEK_API_KEY = "sk-..."
$env:DASHSCOPE_API_KEY = "sk-..."
$env:MINIMAX_API_KEY = "..."

uv run python benchmarks/run_multi_model_eval.py --vendors deepseek,qwen,qwen-vl,minimax
```
