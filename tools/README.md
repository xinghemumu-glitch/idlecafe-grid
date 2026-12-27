# 离线工具索引

[项目首页](../README.md) · [文件与字节数](../docs/evidence.md) · [完整说明与验证边界](../docs/toolkit.md)

全部工具只用 Python 3.10 或更新版本的标准库。以仓库根目录为工作目录，无需显卡、网络或管理员权限。演示数据均为合成样本。

另见[不可拆分阶段筛查、内置状态机与协议反例、实验数据分析](validation.md)。

## 容量与逐卡放置 · `capacity.py`（#2）

```powershell
python tools/capacity.py --pool 40x6 20x14 --uplink-gbps 10 --desktop-gbps 1
python tools/capacity.py --pool 50x6
python tools/capacity.py --pool 40x6 20x14 --layers 40            # 40 层等大近似的逐卡放置检查
python tools/capacity.py --pool 60x14 --lose-n 3 --layers 40 --json
python tools/capacity.py --pool 40x14 --layer-bytes layers.json --variant Q2_K
python -m unittest discover -s tests -v
```

- `--pool` 接受多个“台数x每台可用 GiB”。同组预算相同，允许 `12x5.5`。请先扣除系统、前台、推理运行时、KV 缓存和安全余量。仅统计有授权且可用的节点。
- `--uplink-gbps` 为服务器可分配的总出口速率，默认 10。`--desktop-gbps` 为每台终端的可用速率，默认 1。均为十进制 Gbit/s。
- `margin` = 预算之和减文件 GiB。`loss_margin` 再扣除预算最大的 `--lose-n` 台（默认 1 台）。负数表示按文件大小估算有缺口。正数仍需逐卡检查分片、算子与实际显存。最大节点退出后能否恢复，还取决于权重副本、KV 缓存和通信组。
- `ideal_transfer_s` 为从单一来源传一份完整文件集合，按所有节点完美并发、无缓存、无冗余的理想下限，向下取整到秒。计算为总字节 × 8 ÷ min(服务器出口, 台数 × 桌面速率) ÷ 10⁹。未计磁盘、协议开销、切分不均、交换机争用和计算时间，不能用于预测每秒 Token 数。
- `--layers N` 把每个变体的总字节均分成 N 层做**近似**放置检查：`contiguous` 要求每层完整落在一张卡上且每卡只放连续的一段（按层序贪心）；`splittable` 允许一层跨连续多张卡切分。两者都不计激活、KV 缓存与运行时开销。
- `--layer-bytes FILE --variant NAME` 使用真实的逐层字节 JSON 数组（例如从分片索引元数据整理），只检查指定变体。
- `--json` 输出机器可读结果，含逐卡已用字节、层区间与剩余字节。默认文字输出与 v0.1 保持一致。

例如 `50x6` 有 300 GiB 预算。按本次锁定的文件大小，Q2_K 仍缺约 11.82 GiB，Q2_K_S 纸面上多约 22.45 GiB。它们是不同的精度变体，不能自行替换。以上示例没有测试模型运行。

**纸面边界示例。** `40x6 20x14` 总预算 520 GiB，对 `upstream`（475.25 GiB）显示余量 +44.75 GiB；但按 40 层等大近似（每层约 11.88 GiB）做 `contiguous` 放置时，6 GiB 卡放不下任何一层，14 GiB 卡每台只能放一层，因此第 21 层即失败。`Q2_K_S` 可连续放通，但一次失去 3 台最大设备后失败。详见 [离线工具集](../docs/toolkit.md)。

## 机位状态机离线回放 · `replay.py`（#4）

```powershell
python tools/replay.py examples/replay/seat38-overnight.jsonl --expect seat-38=ELIGIBLE --trace results/seat38.trace.jsonl
python tools/replay.py examples/replay/switch-a-to-b.jsonl --expect seat-07=READY --expect seat-12=READY
```

- 输入是合成事件 JSONL（`session`、`snapshot`、`authorize`、`lease`、`probe`、`work`、`local_stop`、`released`、`recheck`、`monitor`、`clock`），字段与状态机说明见脚本头部和 [架构文档](../docs/architecture.md)。
- 实现 `UNKNOWN → ELIGIBLE → LOADING → READY → BUSY → RELEASING → BLOCKED`；未知状态、会话非 IDLE、序号缺口、租约过期（按 `mono_ms`）、监控异常、撤权、重启新 `boot_id` 都保持禁用或触发本地停止；`recheck` 之前不恢复算力。
- `--trace` 写出逐条转移；`--summary` 写出汇总；`--expect SEAT=STATE` 用于断言，失败退出码 1；事件格式错误退出码 2。

## 平台调度与账本模拟 · `sim.py`（#8、#9）

```powershell
python tools/sim.py --scenario examples/sim/two_store.json --policy compare --verbose
python tools/sim.py --scenario examples/sim/two_store.json --policy rr --json-out results/sim-rr.json
```

- 场景 JSON 定义实例（门店、版本、变体、上下文、槽位、速度、首 Token 与预填充耗时）、合成请求、故障（下线/重建/迟到回包）、取消、重复回调、重复提交与限流。
- `rr` 为健康兼容且有空闲槽位的实例轮询；`eft` 选择预计完成时间最短的实例。输出成功率、各终态、重试、P95 首 Token、有效吞吐、旧代次拒收、重复回调忽略与不变量检查。
- 不变量：每个请求只有一个终态；仅成功且首次回调入账；重试/中断/失败/取消不计量；无模型或版本替换；无重复扣费。全部为**模拟值**，不是实测。

## E3 合成任务与报告 · `make_tasks.py`、`e3_report.py`、`e4_report.py`（#6、#7）

```powershell
python tools/make_tasks.py --out results/e3-tasks.jsonl --count 100 --seed 20261228
python tools/make_tasks.py --verify results/e3-predictions.jsonl --tasks results/e3-tasks.jsonl --json-out results/e3-score.json
python tools/e3_report.py --input examples/bench/e3_stage_trace_sample.jsonl --md-out results/e3-report.md
python tools/e4_report.py --input examples/bench/e4_sample_records.jsonl --md-out results/e4-report.md --strict
```

- `make_tasks.py` 生成四类共 100 条可自动核验的合成任务：短答案、中文指令、结构化 JSON、长文本边界；预测文件为 `{"id": "...", "output": "..."}`。不调用模型。
- `e3_report.py` 汇总逐阶段 trace（计算/等待/传输字节/峰值显存/最大误差/正确性），按 `scope` 区分 `microbenchmark` 与 `full_model`，避免用局部微基准推断整体速度。
- `e4_report.py` 汇总逐请求记录，按变体/输入长度/并发/缓存分组给出成功率、首 Token P50/P95/最大值、生成速度、有效吞吐；仅对 128 输入、并发 1 的交互档给出 `PASS`/`FAIL`/`INSUFFICIENT_SAMPLES` 判定（`PASS` 需至少 100 个成功样本）。
- `examples/bench/` 下的样本为合成演示数据，不能当作实验结果。

## 本地退让合成原型 · `client/`（#5）

```powershell
python -m client.trial --scenario customer_arrival --trials 30 --lease-s 1.5 --out results/e1-synthetic-customer.json
python -m client.trial --scenario controller_disconnect --trials 10 --lease-s 1.5
```

- 场景：`customer_arrival`（模拟顾客到达事件）、`manual_stop`（手动停止文件）、`controller_disconnect`（停止续租）、`monitor_killed`（监控进程被杀且断联）、`monitor_absent`（无监控进程，仅靠本地租约）。
- Windows 使用 `Local\IdleCafeGrid.Stop.<name>` 命名事件；计时使用高分辨率单调时钟 `time.perf_counter()`，跨进程可比。
- 负载是 **CPU 合成缓冲**，不是 GPU 客户端；报告明确标注 `gpu_verified: false`。E1/E2 的显存回落、帧时间、无盘启动与 Win10/Win11 对照必须在授权测试机上另测。

## 文档与一致性检查 · `check_docs.py`

递归扫描仓库内 Markdown，检查未闭合代码围栏、`json` 代码块可解析、相对链接存在且不出仓库、标题锚点存在。示例数据见 `examples/`，实验记录规范见 [results/README.md](../results/README.md)。
