---
doc_id: fusion-bench/readme
product: fusion-bench
class: platform
entry: service
audience: engineer
status: draft
version: 0.4.38
updated: 2026-11-20
owner: "@dahai"
doc_type: readme
title: { zh: "Fusion-Bench — MLX 模型评测与自动调优工作台（中文）", en: "Fusion-Bench — MLX benchmarking and auto-tuning workbench (Chinese)" }
source_of_truth:
  - README_CN.md
---

<div align="center">

# Fusion-Bench

**MLX 模型性能评测与自动调优工作台**

在 Apple Silicon 上本地运行、评测和自动调优 AI 模型——完全离线，数据不出设备。

[![Tests](https://img.shields.io/badge/Tests-1195-success.svg)](tests/)
[![Python](https://img.shields.io/badge/Python-3.12+-3776AB.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[English](README.md) · [快速开始](#快速开始) · [CLI 参考](#cli-参考) · [架构](#架构) · [文档](docs/)

</div>

---

## 为什么选择 Fusion-Bench？

| 特性 | Fusion-Bench | lm-eval-harness | opencompass |
|------|-------------|-----------------|-------------|
| **MLX 原生** | ✅ fusion-mlx API | ❌ torch/HF | ❌ torch/HF |
| **Apple Silicon 优化** | ✅ Metal 监控 | ❌ | ❌ |
| **量化对比** | ✅ 4/8/16-bit | ❌ | ❌ |
| **自动参数调优** | ✅ | ❌ | ❌ |
| **评测任务** | 2082 (兼容 lm-eval) | 2082 | 100+ |
| **本地离线** | ✅ 100% | ✅ | ✅ |
| **bench.dpdns.org 集成** | ✅ 直接写入数据库 | ❌ | ❌ |

**一句话：** Fusion-Bench 是在 Apple Silicon 上评测和调优 MLX 模型的最快方式——直接集成 [bench.dpdns.org](https://bench.dpdns.org)。

---

## 快速开始

### 前置条件

- macOS Apple Silicon (M1–M5)
- Python 3.12+
- [fusion-mlx](https://github.com/dahai80/fusion-mlx) 运行在 `localhost:11432`

### 安装

```bash
git clone https://github.com/dahai80/fusion-bench.git
cd fusion-bench
pip install -e ".[test]"
```

### 运行评测

```bash
# 列出可用任务
fusion-bench list-tasks

# 测试模型速度
fusion-bench speed --model qwen3.5-9b

# 运行评测任务（需要 lm-evaluation-harness）
fusion-bench run mmlu --model qwen3.5-9b

# 自动调优模型参数
fusion-bench tune --model qwen3.5-9b

# 多模型对比
fusion-bench compare --models qwen3.5-9b,deepseek-v4 --tasks mmlu,gsm8k

# 量化等级对比
fusion-bench quant --model qwen3.5-9b
```

### 提交结果到 bench.dpdns.org

```python
from fusion_bench.reporter.bench_site_db import BenchSiteDB
from fusion_bench.engine.benchmark import BenchmarkRunner

import asyncio

async def main():
    # 1. 运行评测
    runner = BenchmarkRunner()
    results = await runner.benchmark("qwen3.5-9b")
    
    # 2. 直接写入 bench-site 数据库
    db = BenchSiteDB()
    for r in results:
        db.insert_from_benchmark(r)
    
    # 3. 结果立即可见: https://bench.dpdns.org
    print(f"已提交! 统计: {db.stats()}")

asyncio.run(main())
```

远程 HTTP 提交遇到 429、5xx 或网络错误会指数退避重试四次；仍失败时保存到 `~/.fusion-bench/pending-bench/`，不会静默丢失结果。运行 `fusion-bench bench-site retry-pending` 重传待提交结果。提交接口默认限制每个客户端 IP 每分钟 30 次，服务端可用 `BENCH_SUBMIT_RATE_LIMIT` 调整。

---

## CLI 参考

| 命令 | 说明 |
|------|------|
| `fusion-bench list-tasks [--pattern]` | 列出可用评测任务 |
| `fusion-bench run <task> [--model] [--max-samples]` | 运行评测任务 |
| `fusion-bench tune [--model] [--max-combinations]` | 自动调优模型参数 |
| `fusion-bench compare --models <m1,m2> [--tasks]` | 多模型对比 |
| `fusion-bench speed [--model] [--runs]` | 测试模型速度 |
| `fusion-bench quant [--model] [--levels]` | 量化等级对比 |
| `fusion-bench profile [--runs] [--max-tokens] [--enable-full-profile]` | 后端抽象推理性能剖析器（issue #40） |
| `fusion-bench harness-bench --model <m> [--harnesses] [--runs] [--abba]` | 同模型 harness 横评：mini-swe vs fusion-harness（issue #48）；`--abba --runs 4` 对称轮换并标记 warmup |
| `fusion-bench swe-capability <generate\|run\|verify> [options]` | 经上游 docker harness 的 Multi-SWE-bench 能力评分（issues #74/#76/#78）；`--suite swebench-lite` 运行外部 50 题套件（issue #90） |
| `fusion-bench headtohead --week <n> [--arms] [--suite]` | 每周 fusion-code vs Claude Code 外部套件对抗评测（issue #91） |
| `fusion-bench mine --week <n> [--gateway-export] [--outcomes-dir] [--out]` | 每周难题挖掘：从网关与 fusion-code 捕获数据生成人工分诊队列 —— 仅本地只读、无 LLM 调用（issue #94） |

仅 REST：`POST /api/v1/judges/sxs/run`（双盲成对 SxS 评审 — 返回 winner/逐维评分/rationale 及槽位 `position_map`；可选持久化）与 `GET /api/v1/judges/sxs/runs`（最近运行记录，`~/.fusion-bench/sxs_runs.db`）— issue #41。

### 选项

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--mlx-url` | `http://localhost:11432/v1` | fusion-mlx API 地址 |
| `--model` | `qwen3.5-9b` | 模型名称 |
| `--output` | `""` | 输出文件路径 (JSON) |

---

## 推理性能剖析器 (issue #40)

基于 fusion-mlx HTTP API 的后端抽象剖析器（不直接 import MLX）。统一 JSON schema — `fusion-bench.profiler/v1`；延迟键严格区分**引擎侧与代理侧、永不合并**；`backend` 键为必填，跨后端数字不得在缺少分后端明细时求平均。

```bash
# 轻量模式（默认）：每次运行边界仅一次时钟读取，开销可忽略
fusion-bench profile --model qwen3.5-9b --runs 3 --max-tokens 128 --output profile.json

# 全量追踪模式（可选）：额外输出逐 token ITL p50/p99。
# 有真实开销（每 token 一次 perf_counter + 列表追加）— CI 中保持关闭。
fusion-bench profile --model qwen3.5-9b --runs 1 --enable-full-profile
```

| 分组 | 键 | 测量点 |
|------|----|--------|
| `engine` | `engine_ttft_ms` (p50/p99)、`prefill_tok_s`、`decode_tok_s`、`engine_itl_p50_p99`（仅全量追踪） | fusion-mlx HTTP 流边界 |
| `agent` | `agent_e2e_ms` (p50/p99) | 客户端整请求墙钟 |
| `memory` | `peak_memory_mb` | fusion-mlx `/stats` |

模式：**轻量**（默认，始终开启）与**全量追踪**（`--enable-full-profile`，CI 中关闭）。样例输出见 `docs/baselines/`。昇腾 NPU 后端不在本范围内。

---

## 同模型 Harness 横评 (issue #48)

Harness-bench 流派（洞察轴 N5/A12）：变量是 **harness** 而非模型。一套确定性 agent 任务（5 个离线沙箱文件任务 + 内容校验器）分别跑在两个驱动同一 fusion-mlx 模型的 harness 上：

- **`mini-swe`** — 中立基线（mini-swe-agent 流派）：仅 bash 工具、线性只增历史、无准入机制。
- **`fusion-harness`** — 相同循环但经由 fusion-harness 内核：LLM 调用走 `LLMFunnel` 计量，bash 调用走 `ToolFunnel` + `PermissionEngine` 准入，每 run 硬 token 预算（`--budget-tokens`）。

每个 任务 × harness 指标：成功率、tokens in/out、缓存命中率（`X-Cache` 溯源，#47 卫生 — 始终 bypass，命中即告警）、耗时、成本，以及 DetourBench 式轨迹差（detours + 一步之差计数，对比任务最小动作参考轨迹）。

```bash
fusion-bench harness-bench --model mlx-community--Qwen3.5-4B-MLX-4bit \
    --mlx-url http://localhost:11434/v1 --runs 1
# 报告：benchmarks/results/harness-comparison/report.{json,md}
```

`fusion-harness` 分支需可 import `fusion_harness`（纯标准库）：`pip install -e fusion-harness`。缺失时该分支报跳过错误，`mini-swe` 照常运行。同时以 `harness-bench` executor 插件（L4）暴露给 Pipeline/REST 调度。样例报告：`benchmarks/results/harness-comparison/`。

---

## 外部任务套件与每周对抗评测 (issues #90/#91)

针对第三方任务源的能力评分 — 不用自建任务，判定一律来自未修改的上游 harness：

- **外部 SWE-bench-lite 套件 (#90)** — `princeton-nlp/SWE-bench_Lite` 的确定性 50 题子集，转换为 Multi-SWE-bench schema 并以逐源 sha256 固定（`bench/external/swebench-lite-50.json`，seed 90）。上游 harness 不支持的仓库在转换期 fail-closed 拒绝，绝不静默跳过。运行：`fusion-bench swe-capability run --suite swebench-lite ...`（子集与 sources 自动解析；`--subset`/`--sources` 仍可用于自定义切片）。
- **每周对抗评测 (#91)** — `fusion-bench headtohead --week 49` 让两个 agent 分支（默认 `cc,fc-glm`，`--arms` 可配）在相同外部套件上对决：每题独立仓库 workspace，prompt 只含 issue 文本，补丁以 `git diff` 对比 pristine 捕获。评分走上游 docker harness 的 pass/fail — 无 LLM 评审。报告记录任务溯源（源数据集 + manifest sha256）与逐题胜者（唯一解决者胜；平局/双败 = 无胜者）。

```bash
# 50 题外部基线，走 swe-capability 管线
fusion-bench swe-capability run --suite swebench-lite --generator agentic \
    --workdir /tmp/swebench-run

# 每周 fusion-code vs Claude Code 差距报告
fusion-bench headtohead --week 49 --arms cc,fc-glm --out benchmarks/results/headtohead/week49.json
```

---

## 架构

```
┌───────────────────────────────────────────────────────────────┐
│                      Fusion-Bench CLI                          │
│  run · list-tasks · tune · compare · speed · quant             │
└───────────────────────────┬───────────────────────────────────┘
                            │
┌───────────────────────────▼───────────────────────────────────┐
│                   评测引擎层                                    │
│  ┌────────────────┐  ┌────────────────┐  ┌─────────────────┐  │
│  │ LMEvalTaskRunner│  │ BenchmarkRunner│  │ ParameterTuner  │  │
│  │ (2082 个任务)   │  │ (速度/显存)    │  │ (自动调优)      │  │
│  └───────┬────────┘  └───────┬────────┘  └────────┬────────┘  │
└──────────┼──────────────────┼─────────────────────┼────────────┘
           │                  │                     │
┌──────────▼──────────────────▼─────────────────────▼────────────┐
│                    MLXModel 适配器                               │
│  generate_until · loglikelihood · tok_encode/decode             │
│           ↓ HTTP API（不直接调用 MLX）                          │
└────────────────────────────────────────────────────────────────┘
           │
┌──────────▼────────────────────────────────────────────────────┐
│  fusion-mlx (/v1/chat/completions, /v1/completions, /v1/models)│
│           ↓                                                    │
│  Apple Silicon MLX 运行时 (Metal GPU)                          │
└────────────────────────────────────────────────────────────────┘
```

### 核心模块

| 模块 | 文件 | 说明 |
|------|------|------|
| 评测引擎 | `engine/benchmark.py` | 速度/显存/稳定性/最大上下文探测 |
| 任务运行器 | `engine/task_runner.py` | 加载 lm-eval 任务 (2082 个) |
| Metal 监控 | `engine/metal_monitor.py` | 通过 system_profiler 采集 GPU 数据 |
| MLX 适配器 | `adapters/mlx_model.py` | lm-eval 兼容模型接口 |
| 参数调优 | `optimizer/tuner.py` | 自动遍历 batch/tokens/temperature |
| 量化对比 | `optimizer/quant_bench.py` | 多量化等级速度/精度对比 |
| 报表生成 | `reporter/report.py` | JSON/Markdown/图表/配置模板 |
| BenchSite 数据库 | `reporter/bench_site_db.py` | 直接写入 bench.dpdns.org 数据库 |
| 缓存 | `cache.py` | SQLite 评测缓存 |
| CLI | `cli.py` | 命令行接口 |

---

## 与 bench.dpdns.org 集成

Fusion-Bench 将评测结果直接写入 [bench.dpdns.org](https://bench.dpdns.org) 的数据库。运行评测后，结果立即可在网站上查看。

```python
from fusion_bench.reporter.bench_site_db import BenchSiteDB

db = BenchSiteDB()
db.insert_from_metrics(metrics, model_name="qwen3.5-9b", quantization="mxfp4")
# → https://bench.dpdns.org/benchmarks/{id}
```

---

## 开发

```bash
# 安装开发依赖
pip install -e ".[test]"

# 运行测试
pytest tests/

# 带覆盖率运行
pytest tests/ --cov=fusion_bench
```

### 测试统计
- **122 个测试**, 0 失败
- **核心模块 96%+** 语句覆盖率
- **Python 3.12+** 兼容

---

## 对比

| 维度 | lm-eval-harness | opencompass | **Fusion-Bench** |
|------|----------------|-------------|-----------------|
| MLX 原生 | ❌ torch/HF | ❌ torch/HF | ✅ fusion-mlx API |
| Metal 监控 | ❌ | ❌ | ✅ system_profiler |
| 量化对比 | ❌ | ❌ | ✅ 4/8/16-bit |
| 自动调优 | ❌ | ❌ | ✅ |
| 评测任务 | 2082 | 100+ | 2082 (兼容) |
| 本地离线 | ✅ | ✅ | ✅ 100% |
| bench.dpdns.org | ❌ | ❌ | ✅ 直接写入数据库 |

---

## 许可证

MIT

## 致谢

- [lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness) — 评测框架参考
- [fusion-mlx](https://github.com/dahai80/fusion-mlx) — Apple Silicon 模型服务
- [bench.dpdns.org](https://bench.dpdns.org) — 社区评测平台
