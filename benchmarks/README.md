# `pcb-eye` Benchmarks（评测集规范）

本目录用于存放赛事要求的 **≥ 3 个可运行真实 `.eprj3` 测试工程** 及 **「裸 VLM 全图审查」vs「接入 `pcb-eye`」** 量化对比评测脚本。

## 一键拉取 3 份官方真实 `.eprj3` 评测工程

为避免仓库体积膨胀，三份真实板子通过稀疏克隆脚本按需下载到 `benchmarks/samples/`（已在 `.gitignore` 中忽略）：

```bash
uv run python benchmarks/fetch_samples.py
```

## 已实测的 3 份真实官方 `.eprj3` 工程基线

| 案例目录 | 来源仓库 | 铜层数 | 器件数 | 走线 / 过孔 | 覆铜（`POUR` / `POURED`） | 丝印文字 | 解析实测 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `case-01-eprj3-example` | `easyeda/easyeda-eprj3-format` | 2 层 | 12 | 2 LINE | 2 POUR / 2 POURED | 12 ATTR | 565 行，0 错误 |
| `case-02-ra6e2-mcu` | `easyeda/easyeda-viewer` (Apache-2.0) | 2 层 | 35（含顶/底层器件） | 485 LINE + 192 ARC / 113 VIA | 11 POUR / 6 POURED | 92 STRING | 5,920 行，0 错误 |
| `case-03-rev3-4layer` | `easyeda/using-easyeda-cli-to-design-pcb-with-ai` | **4 层**（Top/Inner1/Inner2/Bottom） | **295** | **2,475 LINE / 380 VIA** | 4 POUR / 4 有效 POURED（14 历史残留已过滤） | 61 STRING + 36 ATTR | 28,631 行，0 错误 |

## 实测命令

```bash
uv run pcb-eye inspect benchmarks/samples/case-01-eprj3-example --probe
uv run pcb-eye inspect benchmarks/samples/case-02-ra6e2-mcu --probe
uv run pcb-eye inspect benchmarks/samples/case-03-rev3-4layer --probe
```

## 量化评测维度（Week 5 对比表模板）

| 指标 | 裸 VLM 直接看全板图 | 接入 `pcb-eye` 引擎 | 提升幅度 |
| :--- | :---: | :---: | :---: |
| 已知缺陷检出率（Recall） | 待实测 | 待实测 | 待实测 |
| 误报率（False Positive Rate） | 待实测 | 待实测 | 待实测 |
| 空间定位精度（坐标/位号准确） | 待实测 | 待实测 | 待实测 |
| 丝印修复后剩余冲突数 | N/A | 待实测 | 待实测 |
| 单次审查平均 Token 消耗 | 待实测 | 待实测 | 待实测 |
| 写回后差分校验 & DRC 通过率 | N/A | 待实测 | 待实测 |
