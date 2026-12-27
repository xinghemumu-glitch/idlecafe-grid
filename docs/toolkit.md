# 离线工具集与验证边界

[项目首页](../README.md) · [风险登记](risks.md) · [RFC-0001](rfcs/0001-pilot-admission-data-isolation-and-stop-conditions.md)

本页索引仓库中不依赖 GPU、门店或外部网络的工具，并写明每个工具**验证了什么、没有验证什么**。所有演示数字来自合成数据或纸面假设，不是门店实测结果。

## 一览

| 工具/文档 | 对应任务 | 作用 | 本仓库中的状态 |
|---|---|---|---|
| [tools/capacity.py](../tools/capacity.py) | #2 | 显存/传输纸面筛查；逐卡连续层或可切分层放置；一次失去 N 台的最大预算 | 单测覆盖；层字节为估算或调用方提供的清单 |
| [tools/replay.py](../tools/replay.py) | #4 | 机位状态机离线回放：换机、挂机锁、重复/乱序、序号缺口、跨日包时、租约过期、重启旧事件 | 单测覆盖；只消费合成 JSONL |
| [tools/sim.py](../tools/sim.py) | #8、#9 | 平台侧离散事件模拟：轮询 vs 最早完成时间、至多重试一次、显式中断、旧 epoch 拒收、幂等账本、限流、取消、模型不匹配拒单 | 单测覆盖；时延为模拟值 |
| [tools/make_tasks.py](../tools/make_tasks.py) | #7（E3 任务集） | 确定性生成 100 条合成任务并校验预测 | 单测与自校验覆盖；未调用任何模型 |
| [tools/e3_report.py](../tools/e3_report.py) | #6 | 汇总逐阶段 trace：计算/等待/传输字节/峰值显存/误差/正确性，按 scope 分离微基准与整模型 | 聚合逻辑有单测；需要真实运行时产生输入 |
| [tools/e4_report.py](../tools/e4_report.py) | #7（E4） | 汇总逐请求记录：成功率、TTFT 分位、生成速度、有效吞吐、交互档判定与样本不足标记 | 聚合逻辑有单测；需要真实推理产生输入 |
| [tools/stats.py](../tools/stats.py) | 共用 | 最近秩法分位数与汇总 | 单测覆盖 |
| [client/](../client/) | #5 | CPU 合成负载的本地退让原型：命名事件停止信号、本地租约、独立监控进程、五种场景的试验编排与报告 | 本机实测通过（CPU 缓冲），示例报告见 [examples/client/](../examples/client/)；**不是 GPU 客户端** |
| [tools/check_docs.py](../tools/check_docs.py) | 工程卫生 | 递归检查 Markdown 代码块、JSON 示例、相对链接与标题锚点 | CI 运行 |
| [RFC-0001](rfcs/0001-pilot-admission-data-isolation-and-stop-conditions.md) | #10 | 试点准入门槛、数据边界与负面清单、停止条件、回滚、清理、责任矩阵、脱敏结论模板 | 草案，待评审 |
| [匿名记录指南](interview-guide.md) | #1 | 门店配置、A→B 换机时间线、关键情形核对表、匿名规则 | 指南与虚构示例；真实内容需门店填写 |

## 常用命令

在仓库根目录，Python 3.10+，仅标准库：

```powershell
# 全部自动化检查
python -m unittest discover -s tests -v
python tools/check_docs.py

# #2 容量与逐卡分层放置
python tools/capacity.py --pool 40x6 20x14 --layers 40
python tools/capacity.py --pool 40x6 20x14 --lose-n 3 --layers 40 --json

# #4 机位状态机回放
python tools/replay.py examples/replay/seat38-overnight.jsonl --expect seat-38=ELIGIBLE --trace results/seat38.trace.jsonl
python tools/replay.py examples/replay/switch-a-to-b.jsonl --expect seat-07=READY --expect seat-12=READY

# #8/#9 平台调度与账本（模拟）
python tools/sim.py --scenario examples/sim/two_store.json --policy compare --verbose

# #6/#7 任务集与报告
python tools/make_tasks.py --out results/e3-tasks.jsonl --count 100 --seed 20261228
python tools/e4_report.py --input examples/bench/e4_sample_records.jsonl
python tools/e3_report.py --input examples/bench/e3_stage_trace_sample.jsonl

# #5 本地退让合成试验（Windows 上使用命名事件；其他平台退化为临时文件）
python -m client.trial --scenario customer_arrival --trials 30 --lease-s 1.5 --out results/e1-synthetic-customer.json
```

## #2 的一个纸面边界：总预算够，不代表连续层放得下

`--pool 40x6 20x14` 的总预算为 520 GiB，`upstream` 文件为 475.25 GiB，旧工具显示余量 +44.75 GiB。把 40 层按**等大近似**（每层约 11.88 GiB）逐卡检查时：

- 6 GiB 的 40 台设备一层也放不下；
- 14 GiB 的 20 台设备每台只能放一层（两层约 23.76 GiB）；
- 因此 `contiguous` 连续层放置在第 21 层失败，尽管总字节足够；`splittable`（允许一层跨卡切分）才能装下。
- `Q2_K`（每层约 7.79 GiB）同样只能用到 20 台 14 GiB 设备；`Q2_K_S`（每层约 6.94 GiB）可在 14 GiB 设备上每台放两层而连续放通，但一次失去 3 台最大设备后失败。

这组结论仅用于说明“总预算充足 ≠ 单个阶段放得下”。真实判断必须换成各分片的实际层字节（`--layer-bytes`）以及运行时激活、KV 缓存与算子支持。

## 已离线验证 vs 仍需实测

| 已由本仓库离线验证（有自动化测试） | 仍需授权硬件/现场才能验证 |
|---|---|
| 容量公式、边界条件、逐卡连续/可切分放置 | 真实分片的层字节、算子兼容、实际显存峰值与 KV 开销 |
| 状态机在换机、挂锁、重复/乱序、缺口、租约过期、重启旧事件下的转移与拒绝 | 真实计费/无盘事件是否及时、有序；门店换机流程是否符合假设 |
| 平台在故障、重试、过期回包、重复回调、取消、限流下的终态与账本一致性 | 真实实例的重建时间、探测通过时间、实际服务档位 |
| 合成任务可生成、可自动校验；报告分位数与档位判定逻辑 | 任何真实模型的通过率、首 Token 延迟、生成速度、有效吞吐 |
| CPU 合成负载下命名事件/租约过期触发停止、停止后不再提交、缓冲释放计时 | E1/E2 的 GPU 显存回落、帧时间、游戏与无盘启动影响、Win10/Win11 对照 |

## 数据边界

这些工具只读写本地合成文件：不连接网吧、不探测设备、不下载权重、不访问计费或实名数据库。`client/` 的“顾客到达”是定时器模拟事件；接入真实机位事件需要另走 [RFC-0001](rfcs/0001-pilot-admission-data-isolation-and-stop-conditions.md) 的授权与隔离评审。
