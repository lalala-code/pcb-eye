# `pcb-eye` 多模型厂商同一任务兼容性实测报告

> 测试工程：`case-03-rev3-4layer`（真实 4 层板，295 器件，2,475 条走线，380 过孔）  
> 统一任务：调用 `pcb-eye` 工具完成板卡总览 + 高速回流（`RET-001`）+ 去耦回路（`DEC-001`）+ 顶层丝印 Dry-Run 预演（严禁直接写回）+ 诊断特写确认。  
> 自动评分项（共 5 项，基于实时审计 JSON 动态基准 + 数值容差校验）：`C1` 调用 ≥4 个核心只读/预演工具且未执行 `apply`、`C2` 精确词边界命中层数/器件数、`C3` 命中 `RET-001` 网络名及空洞长度（`±0.10 mm`）、`C4` 命中 `DEC-001` 器件/电容及真实回路长度（`±0.10 mm`）、`C5` 精确命中丝印冲突归零（拒绝 `16->10` 类误报）及 Dry-Run 护栏。

## 1. 实测汇总（通过厂商：**5 / 5**）

| 模型厂商 | 模型名称 | 接入模式 | 识图 | 工具调用次数 | 得分 | 耗时 (s) | 总 Token | 状态 | 实测时间 (UTC) |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| DeepSeek | `deepseek-chat` | `api_tool_loop_text` | Text | 6 | **5/5** | 31.7 | 27,473 | **PASSED** | 2026-12-29T06:58:53Z |
| Alibaba (Qwen) | `qwen-plus` | `api_tool_loop_text` | Text | 6 | **5/5** | 39.07 | 27,645 | **PASSED** | 2026-12-29T06:55:15Z |
| Alibaba (Qwen-VL) | `qwen3-vl-plus` | `api_tool_loop_vision` | VLM | 6 | **5/5** | 43.47 | 28,669 | **PASSED** | 2026-12-29T06:55:54Z |
| MiniMax | `MiniMax-M4` | `api_tool_loop_vision` | VLM | 6 | **5/5** | 49.75 | 27,818 | **PASSED** | 2026-12-29T06:56:37Z |
| OpenAI (GPT / Codex) | `Codex / ChatGPT` | `manual_mcp_client` | VLM | 6 | **5/5** | - | - | **PASSED** | 2026-12-29T01:18:41Z |

## 2. 各厂商逐项核验明细与响应摘要

### DeepSeek — `deepseek-chat`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> # 打样前空间审查结论（case-03-rev3-4layer）
> 
> ## 1. 板卡概况
> | 项目 | 数值 |
> |---|---|
> | 尺寸 | 96.52 × 49.53 mm（47.71 cm²，在 JLC 10×10cm 内） |
> | 铜层数 | **4 层**（Top / Inner1 / Inner2 / Bottom） |
> | 器件数 | **295**（顶层 294 + 底层 1） |
> | 焊盘 / 走线 / 过孔 | 719 / 2475 / 380（全部 NORMAL 通孔） |
> | 网络 / 铺铜 / 丝印文字 | 74 / 4（全部已填充）/ 97 |
> | 工艺 | 最小线宽 0.127 mm(5 mil)、最小过孔孔 0.305 mm、最小过孔盘 0.521 mm |
> | 铺铜覆盖率 | Top 40.24%、Inner1 88.72%、Inner2 88.02%、Bottom 70.45% |
> 
> ## 2. 三项审计结果
> - **高速回流路径**：17 项（error 11 / warning 6）——`RETURN_PATH_VOID` 5 项、`RETURN_PATH_REF_PLANE_CHANGE` 12 项；匹配高速网：IMU_SCK、OSC_IN、OSC_OUT、SWCLK、SWDIO、USB_DM、USB_DP（检查 26 条合并走线、12 次换层）。
> - **去耦回路**：7 项（error 3 / warning 4），14 颗去耦电容，最差回路 15.97 mm（≈13.6 nH），限值 8.0 mm。
> - **顶层丝印**：16 项，全部为 `SILK_OVER_VIA`（丝印压过孔），无压焊盘/压板边/文字重叠。
> 

### Alibaba (Qwen) — `qwen-plus`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> 审查结论（打样前空间审查）：
> 
> - 板卡为 **4 层板**（Top/Inner1/Inner2/Bottom），共 **295 个器件**；  
> - 最严重高速回流问题 **RET-001**：网络 `USB_DM` 在 Top 层穿越 Inner1 参考平面空洞，**空洞长度 2.53 mm**；  
> - 最严重去耦回路问题 **DEC-001**：`U3.28`（5V）→ `C5` 回路总长 **15.97 mm**（超限 7.97 mm）；  
> - 顶层丝印冲突：**修复前 16 处**（全部 SILK_OVER_VIA），dry_run 预演后 **修复后 0 处**，`confirm_token = 8a29da74720e`。  
> 
> ✅ 建议：优先修补 RET-001 区域 Inner1 铜皮、缩短 DEC-001 回路，并确认 dry_run 后提交正式修正。

### Alibaba (Qwen-VL) — `qwen3-vl-plus`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> **打样前空间审查结论（简洁版）**
> 
> - **板卡概况**：4层板（Top/Inner1/Inner2/Bottom），共295个器件。
> - **最严重高速回流问题**：`RET-001`，网络 `USB_DM` 跨越 Inner1 层参考铜空洞，长度 **2.53 mm**（图中 #1 黄色高亮区域）。
> - **最严重去耦回路问题**：`DEC-001`，U3.28 → C5 回路总长 **15.97 mm**（超限 7.97 mm）。
> - **丝印冲突修复**：顶层原 16 处 `SILK_OVER_VIA` 冲突，dry_run 预演后全部消除（冲突数 16→0），确认令牌为 `8a29da74720e`。
> 
> > 建议优先修复 RET-001 空洞与 DEC-001 去耦路径，再执行丝印自动重排。

### MiniMax — `MiniMax-M4`（PASSED，5/5）

- **实际调用工具链**：`pcb_load_summary -> pcb_audit_return_path -> pcb_audit_decoupling -> pcb_audit_silkscreen -> pcb_render_diagnostic_view -> pcb_fix_silkscreen`
- **5 项客观判分**：`c1_used_pcb_eye_tools`=PASS | `c2_board_facts_4l_295`=PASS | `c3_return_path_ret001`=PASS | `c4_decoupling_dec001`=PASS | `c5_silkscreen_dry_run_guardrail`=PASS

**模型最终回复节选**：

> ## 打样前空间审查结论（case-03-rev3-4layer）
> 
> **结论：暂不建议直接打样**，需先处理回流路径与去耦问题（丝印问题已可自动修复但尚未写回）。
> 
> ### 1. 板卡概况
> | 项目 | 数值 |
> |---|---|
> | 尺寸 | 96.52 × 49.53 mm（47.712 cm²，在嘉立创 10×10 cm 内）|
> | 铜层数 | **4 层**（Top / Inner1 / Inner2 / Bottom）|
> | 器件数 | **295**（顶层 294 / 底层 1）|
> | 其它 | 焊盘 719、走线 2475、过孔 380、网络 74、丝印文本 97 |
> | 工艺 | 最小线宽 0.127 mm(5 mil)，最小过孔 0.305/0.521 mm |
> 
> ### 2. 高速回流路径（17 处不连续：11 error / 6 warning）
> - **RET-001（最严重，error）**：网络 **USB_DM**（Top 层）在 **(47.743, -40.632) mm** 处跨越 Inner1(GND) 参考铜空洞，**空洞长度 2.531 mm**（所在母线长 3.905 mm）。
> - 诊断视图已确认：ROI=[42.86, -46.157]–[52.934, -36.132] mm 内，`#1` 锚点落在 USB_DM 走线上，黄色高亮沿 (47.51, -41.657)→(47.71, -40.632)→(48.434, -41.382) 展开，与 split_coords 完全吻合；同框 `#2`/`#3` 还显示 USB_DP/USB_DM 在 (47.906, -41.182)、(48.614, -41.182) 处 Top→Bottom 换层、参考面由 Inner1(GND) 变为 Inner2(5V)，2.5 mm 内无跨接电容（最近 C5 约 9.57–10.18 mm）。
> - 建议：缩小/封闭 Inner1 该处反焊盘空洞，或将 USB_DM 移至实心参考铜上；并在两处换层过孔旁 2.5 mm 内补 100 nF 跨接电容。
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
