# `pcb-eye` Benchmarks（评测集与量化对比报告）

本目录包含赛事要求（AC-07）的 **3 份可运行真实官方 `.eprj3` 测试工程**、**20 项 Ground-Truth 缺陷/阴性对照评测脚本**、**500 器件 4 层大板压测**，以及 **「裸文本 / 裸 VLM 全图审查」vs「接入 `pcb-eye`」** 量化对比报告。

## 一键拉取 3 份官方真实 `.eprj3` 评测工程并复现评测

为避免仓库体积膨胀，三份真实板子通过稀疏克隆脚本按需下载到 `benchmarks/samples/`（已在 `.gitignore` 中忽略）：

```bash
uv run python benchmarks/fetch_samples.py
uv run python benchmarks/run_benchmark.py --out benchmarks/results
```

完整自动化评测输出见：
- [benchmark_report.md](results/benchmark_report.md)（完整 20 用例明细 + 3 块真实板 + 500 器件压测）
- [benchmark_report.json](results/benchmark_report.json)（原始机读数据）

## 已实测的 3 份真实官方 `.eprj3` 工程基线

| 案例目录 | 来源仓库 | 层数 | 器件 / 焊盘 / 走线 / 过孔 | `.epcb2` 体积 / 行数 | 全量审计耗时 | 峰值内存 | 文本 Token 压缩 | TopSilk 自动修复 & 官方校验 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `case-01-eprj3-example` | `easyeda/easyeda-eprj3-format` | 2L | 12 / 25 / 2 / 0 | 129.5 KB / 565 行 | **88.3 ms** | 1.14 MB | 95.22% | `0 -> 0` / PASS (`delta=0`) |
| `case-02-ra6e2-mcu` | `easyeda/easyeda-viewer` (Apache-2.0) | 2L | 35 / 164 / 677 / 113 | 2,185.9 KB / 5,920 行 | **565.8 ms** | 19.76 MB | 98.54% | `1 -> 0` / PASS (`delta=0`) |
| `case-03-rev3-4layer` | `easyeda/using-easyeda-cli-to-design-pcb-with-ai` | **4L** | **295 / 719 / 2,475 / 380** | 4,907.0 KB / 28,631 行 | **2,083.3 ms** | 41.56 MB | **99.45%** | **`16 -> 0`** / PASS (`delta=0`) |

## 量化评测对比总览（AC-07 实测）

| 指标 | 裸文本 / 裸 VLM 直接看全板图 | 接入 `pcb-eye` 引擎 | 提升幅度 / 说明 |
| :--- | :---: | :---: | :--- |
| 20 用例缺陷检出率（Recall） | 4/13 内层/底层缺陷在顶视图 **100% 遮挡**；7/13 缺陷 <14px ViT Patch 或被遮挡 | **100.0%**（15/15 正例全检出） | 矢量几何 + 拓扑图彻底消除像素与遮挡盲区 |
| 误报率（FPR，5 项阴性对照） | 易误判“假近真远”电容与电源轨 | **0.0%**（0/5 误报） | 精确过滤 `USB_VBUS` 等非高速网络与安全余量 |
| 空间定位精度（误差均值） | 无精确坐标 | **0.000 mm**（最大 0.001 mm） | 精确到焊盘/过孔/丝印几何中心 `(x, y) mm` |
| ROI 诊断图有效光学分辨率 | 4 层板全图约 `13.7 px/mm` | 平均提升 **3.54×** | 自动 ROI 裁切 + `mm` 坐标网格 + `#1/#2` Set-of-Mark |
| 4 层板审查输入 Token 消耗 | 直喂 `.epcb2` 约 **1,248,341 tokens** | 摘要 JSON + 1024px 诊断图 ≈ **7,682 tokens** | 文本压缩 **99.45%**（~160× 总体降本） |
| 丝印自动避让（真实 4 层板） | N/A | **`16 -> 0` 冲突**（100% 消除） | 支持 Dry-Run 对比图 + 自动备份 + SHA-256 精确回滚 |
| 写回后官方差分校验通过率 | N/A | **100.0%**（3/3 真实工程 `delta=0`） | 严格写入 `PCB` 区段末尾 + `validate-source.js` 护栏 |
| 500 器件 4 层大板压测 | 上下文严重溢出 / 渲染失真 | **1,130.3 ms**，峰值 **11.55 MB** | 满足 300+ 器件大板秒级响应与低内存目标 |

## 多模型厂商同一任务兼容性评测（`run_multi_model_eval.py`）

使用同一真实 4 层板（`case-03-rev3-4layer`）任务与统一 5 项确定性评分标准，验证不同厂商 LLM/VLM 调用 `pcb-eye` 工具链与 Set-of-Mark 特写图的兼容性（API Key 仅从环境变量或已被 `.gitignore` 忽略的 `.env.local` 读取，绝不写入日志或报告）：

```powershell
# 1. 在当前终端临时注入已有厂商的 API Key（支持 DeepSeek / Qwen / Qwen-VL / MiniMax / OpenAI / Gemini / GLM / Kimi）
$env:DEEPSEEK_API_KEY = "sk-..."
$env:DASHSCOPE_API_KEY = "sk-..."
$env:MINIMAX_API_KEY = "..."

# 2. 一键自动跑通工具调用 + 视觉复核并生成多厂商报告
uv run python benchmarks/run_multi_model_eval.py --vendors deepseek,qwen,qwen-vl,minimax

# 3. 合并来自桌面 MCP 客户端（如 OpenAI 客户端 / Cursor / Antigravity）的实测记录
uv run python benchmarks/run_multi_model_eval.py --merge-manual `
  --vendor-label "OpenAI (Client MCP)" --model-override "gpt-5" --vision `
  --response-file out/openai_reply.txt `
  --tools-used "pcb_load_summary,pcb_audit_return_path,pcb_audit_decoupling,pcb_audit_silkscreen,pcb_render_diagnostic_view,pcb_fix_silkscreen"
```

运行后自动生成 `benchmarks/results/multi_model_compatibility.md` 与 `benchmarks/results/multi_model_results.json`。
