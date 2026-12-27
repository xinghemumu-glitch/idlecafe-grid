# 闲时网吧算力集群智能调配系统

**IdleCafe Grid** · Windows 10 / 11 · 无盘网吧 · 分布式推理研究

[English](README.en.md) · [项目计划书](docs/plan.md) · [研发路线](https://github.com/xinghemumu-glitch/idlecafe-grid/milestones) · [参与讨论](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions) · [提交建议](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new/choose)

> **当前阶段：离线原型验证。** 仓库包含项目计划、架构、实验协议和离线容量估算工具。尚无可安装的计算客户端、线上 API 或经过验证的门店性能数据。

一个顾客在凌晨两点坐到 38 号机，后台的推理任务会发生什么？我们希望这台机器立刻把资源还给顾客，正在运行的请求能明确地完成、重试或报告中断，其他座位仍然可以正常使用。

本项目研究如何利用网吧现有服务器和闲置显卡运行固定版本的 **DeepSeek-V4.1-Flash-1214**。第一步是在普通千兆局域网里测清楚模型能否装下、请求需要等多久、少一台机器会怎样。

**首轮征求意见**　[38 号机突然有人上机，应该怎样退让？](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions/11)

没写过代码也可以参与。可以[补充一次匿名换机流程](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/1)，也可以[独立复核模型容量](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/2)。只需描述现场限制，无需上传后台截图或安装程序。

## 先从这里开始

| 你想了解什么 | 从哪里开始 |
|---|---|
| 目标、范围、分工、阶段验收和停止条件 | [项目计划书](docs/plan.md) |
| 五个模块如何协作，如何应对抢占与故障 | [系统架构与接口约定](docs/architecture.md) |
| 门店有哪些系统，怎样验证上下机、恢复和无盘兼容性 | [门店适配与现场清单](docs/site.md) |
| 怎样做可复现实验，如何报告负面结果 | [实验协议](docs/experiments.md) · [实验记录模板](docs/result-template.md) |
| 模型版本、精度、文件大小与来源 | [证据与限制](docs/evidence.md) |
| 数据、授权、计量和服务上线需要满足什么条件 | [风险与上线检查](docs/risks.md) |

## 系统设计

```mermaid
flowchart TB
    User["API 请求（规划）"] --> Cloud["平台：按完整实例分流、计量"]
    Cloud --> A["门店 A：本地调度与权重缓存"]
    Cloud --> B["门店 B：独立实例"]
    Bill["计费与无盘系统"] -->|"授权的机位事件"| A
    A --> Win["Windows 计算节点"]
    Win --> GPU["本店 GPU 组成的固定推理实例"]
    Guest["上机 / 撤回授权 / 本地停机"] -->|"优先退让"| Win
```

- **先保证座位可用。** 首轮实验只在获准的隔离测试设备上运行。会话不明、监控异常、顾客上机或本地停机都应触发退让。包夜、锁屏、无键鼠输入都不能证明机器空闲。
- **先测一家店。** 面向 50～100 台混合显卡、16 GiB 系统内存、千兆到桌面和万兆骨干。跨店只分配完整请求，先验证固定分组，再研究动态替换。
- **让结果可核对。** 明确区分文件大小、实际显存、冷启动、首个 Token 延迟、有效吞吐和恢复时间。原始权重与不同量化版本分别报告。
- **不承诺无感或收益。** 未通过游戏兼容、安全和授权检查前，不用于营业环境或真实客户数据。

## v0.3 · 离线验证工具集

[工具与验证边界](docs/toolkit.md) · [架构反例评审](docs/architecture-review.md) · [匿名访谈指南](docs/interview-guide.md) · [试点准入 RFC](docs/rfcs/0001-pilot-admission-data-isolation-and-stop-conditions.md)

| 研究问题 | 工具选择 |
|---|---|
| 一组卡放得下吗？ | [逐层放置和多机退出](tools/README.md)；[单阶段大小反例](tools/validation.md)。文件分片不一定是运行时切分单位。 |
| 上机时会发生什么？ | [CPU 合成退让](client/trial.py)验证进程与租约；[事件回放](tools/replay.py)读 JSONL；[内置反例](tools/seat_state.py)检查状态转移。 |
| 两家店怎样分流和对账？ | [场景模拟](tools/sim.py)比较策略；[协议模拟](tools/protocol_sim.py)检查重试和账本。 |
| 如何分析实验？ | [任务生成与 E3/E4 报告](docs/toolkit.md)及[帧时间、分位数和记录检查](tools/validation.md)。 |

以上是独立的离线工具。合成 CPU 缓冲释放不证明 GPU 显存已归还，模拟时延不代表实际门店性能。

## 原型与招商展示

[首轮技术及收益复核](docs/review.md) · [调度模拟器](scheduler.py) · [收益测算](economics.py) · [官网源码](site/index.html)

下载仓库后用浏览器打开 `site/index.html`，可切换三种收益假设。运行 `python scheduler.py` 回放 38 号机退让，`python economics.py --json` 查看两种计费口径。均为离线模拟，不会启动 GPU 服务。

## 五分钟做一次纸面估算

使用 Python 3.10+，无需 GPU、管理员权限或外部依赖。下例中的 6 和 14 是每台机器**已经扣除预留后的假设可用 GiB**，不是显卡标称容量。

```powershell
git clone https://github.com/xinghemumu-glitch/idlecafe-grid.git
Set-Location idlecafe-grid
python tools/capacity.py --pool 40x6 20x14 --uplink-gbps 10 --desktop-gbps 1
python -m unittest discover -s tests
```

示例有 520 GiB 总预算，最大节点退出后剩 506 GiB。工具还会给出只考虑传输速率的理想时间下限。[读懂结果和局限](tools/README.md)。这一步不会连接网吧、扫描设备或下载模型。

## 一起做什么

- **网吧老板与维护人员**可以分享匿名配置、换机流程、无盘重启规律及不能打扰的业务时段。
- **Windows 与推理开发者**可以认领[开放任务](https://github.com/xinghemumu-glitch/idlecafe-grid/issues)，提供可复现的兼容性、通信或故障恢复实验。
- **有不同意见**请直接到 [Ideas](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions/categories/ideas) 讨论，或提交 [RFC](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=proposal.yml)。欢迎指出方案行不通的条件。

阅读[贡献指南](CONTRIBUTING.md)和[社区约定](CODE_OF_CONDUCT.md)。安全问题请[私密报告](SECURITY.md)，不要公开门店标识、顾客信息、凭证或原始日志。

## 许可证

仓库原创代码与文档采用 [Apache License 2.0](LICENSE)。第三方模型、驱动、推理框架、计费和无盘软件各自适用原许可。仓库不分发权重或厂商软件，与文中厂商无隶属或背书关系。
