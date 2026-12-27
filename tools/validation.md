# 离线工具与验证

[项目首页](../README.md) · [文件与字节数](../docs/evidence.md) · [技术评审](../docs/architecture-review.md) · [实验协议](../docs/experiments.md)

全部工具只用 Python 3.10+ 标准库，在仓库根目录运行，无需显卡、管理员权限、网络或门店访问。所有输出要么是**文件级下界筛查**，要么是**合成事件模拟**，不得作为实测性能或部署承诺。

## 1. 离线容量筛查 · `stage_check.py`

```powershell
python tools/stage_check.py --pool 40x6 20x14 --uplink-gbps 10 --desktop-gbps 1
python tools/stage_check.py --pool 40x6 20x14 --placement --counterexample
python tools/stage_check.py --pool 60x6 --variant Q2_K_S --placement --json
```

- `--pool` 接受多个“台数x每台可用 GiB”。同组预算相同，允许 `12x5.5`。请先扣除系统、前台、推理运行时、KV 缓存和安全余量。仅统计有授权且可用的节点。
- `--uplink-gbps` 为服务器可分配的总出口速率，默认 10。`--desktop-gbps` 为每台终端的可用速率，默认 1。均为十进制 Gbit/s。
- `--overhead-gib` 可从每台设备预算中再扣除运行时/缓存预留；`--stage-gib` 可声明必须落在单台设备上的最大不可分割阶段。
- `margin` = 预算之和减文件 GiB。`loss_margin` 再扣除预算最大的一台。负数表示按文件大小估算有缺口。正数仍需逐卡检查分片、算子与实际显存。最大节点退出后能否恢复，还取决于权重副本、KV 缓存和通信组。
- `ideal_transfer_s` 为从单一来源传一份完整文件集合，按所有节点完美并发、无缓存、无冗余的理想下限，向下取整到秒。计算为总字节 × 8 ÷ min(服务器出口, 台数 × 桌面速率) ÷ 10⁹。未计磁盘、协议开销、切分不均、交换机争用和计算时间，不能用于预测每秒 Token 数。
- `--placement` 增加放置必要条件筛查：按文件数均分估算 `avg_shard`，并与单机最大可用预算比较。`SCREEN_PASS` 仅表示必要条件成立；`STAGE_TOO_LARGE` 表示总预算够但单个阶段放不下。

例如 `50x6` 有 300 GiB 预算。按本次锁定的文件大小，Q2_K 仍缺约 11.82 GiB，Q2_K_S 纸面上多约 22.45 GiB。它们是不同的精度变体，不能自行替换。以上示例没有测试模型运行。

**Issue #2 合成反例。** 公开元数据显示分片大小高度不均：Q2_K_S 最大单文件约 103.00 GiB、upstream 最大单文件约 94.565 GiB，均高于按文件数均分的估算值。因此：

```
--pool 60x6 (Q2_K_S)：预算 360.00 GiB > 文件 277.55 GiB，但最大单文件 103.00 GiB > 单机 6 GiB
--pool 60x9 (upstream)：预算 540.00 GiB > 文件 475.25 GiB，但最大单文件 94.565 GiB > 单机 9 GiB
```

运行 `--counterexample` 可直接复现这两个「总预算充足、单个阶段放不下」的例子。逐文件字节见 [证据页](../docs/evidence.md)，完整分析见[技术评审](../docs/architecture-review.md)。

## 2. 机位状态机离线回放 · `seat_state.py`

对应 [Issue #4](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/4)、[门店适配](../docs/site.md) 与 [架构约定](../docs/architecture.md)：

```powershell
python tools/seat_state.py --list
python tools/seat_state.py --check
python tools/seat_state.py --scenario swap_a_to_b --json
```

- 合成事件字段对齐最小数据契约：`seat_id`、`boot_id`、`sequence`、`kind`、`source`，可附本地时间 `at` 与包夜截止时间 `until`。
- 五个内置场景：`swap_a_to_b`（A 换 B）、`lock_overnight_window`（挂机锁与跨日包夜）、`ordering_and_gap`（重复/乱序/序号缺口）、`disconnect_and_reboot`（接口失联与重启）、`revoke_and_maintenance`（撤回授权与维护）。
- 不变式：未知状态禁用；序号缺口先停并需全量快照恢复；重启产生新 `boot_id`，旧事件一律忽略；时段窗口无时钟时按禁用处理；挂机锁、包夜、锁屏均不证明空闲。
- 工具只验证状态逻辑，不对接任何厂商计费或无盘接口，也不读取实名或计费私库。

## 3. 抢占与双店账本模拟 · `protocol_sim.py`

对应 [Issue #8](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/8) 与 [Issue #9](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/9)：

```powershell
python tools/protocol_sim.py --check
python tools/protocol_sim.py --demo --json
```

- 抢占侧：加载、首 Token 前、输出中、工具副作用、多机连续退出与重启后旧代次回包。强制本地先停、旧 epoch 拒收、单请求单终态、仅在零输出且无副作用时至多重试一次、恢复时间从正确探测通过计。
- 路由侧：两店容量/版本/速度不同，对照轮询与预计完成时间策略；覆盖一店退出、同时满载、有界排队、取消、重复回调与版本不符拒单。账本要求成功集合与计费集合一致、不重复结算、不暗换模型。
- 所有时间均为合成秒，服务时间模型为 `1 + input_tokens/1000` 除以站点相对速度；仅用于比较策略逻辑，不能推断真实吞吐或延迟。

## 4. 实验记录校验与统计分析 · `analyze_results.py`

对应 [实验协议 E0–E6](../docs/experiments.md) 与 [结果模板](../docs/result-template.md)：

```powershell
python tools/analyze_results.py --demo
python tools/analyze_results.py --check-record results/2026-12-28-E1-lab.md
python tools/analyze_results.py --csv samples.csv --metric frame_ms --group group --frame-times
```

- 分位数采用最近秩法：P95 为升序第 ⌈0.95 × n⌉ 个值。样本不足 100 时给出警告，要求附最大值与样本数，不独立据此承诺尾延迟。
- `1% low FPS` 口径显式登记为 `1000 ÷ 最慢 ⌈0.01 × n⌉ 帧的平均值`；报告时须同时给出帧时间样本与口径。
- 对照比较支持「增幅不超过阈值」（帧时间 P99、无盘启动 P95）与「降幅不超过阈值」（1% low FPS），阈值默认 5%，与 E2 建议一致。
- 记录校验检查必需章节、数值格式、P50 ≤ P95 ≤ 最差，并对疑似 IP、邮箱、手机号、身份证号与凭证字段给出脱敏提醒。提醒是启发式检查，不能替代人工审核。

## 5. 文档结构检查 · `check_docs.py`

```powershell
python tools/check_docs.py
```

离线检查 Markdown 代码围栏闭合、JSON 代码块可解析，以及相对链接是否存在且不越出仓库根目录。

## 6. 统一本地检查

```powershell
python -m unittest discover -s tests -v
python tools/check_docs.py
python tools/stage_check.py --pool 40x6 20x14
python tools/seat_state.py --check
python tools/protocol_sim.py --check
python tools/analyze_results.py --demo
```
