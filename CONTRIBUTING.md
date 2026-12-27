# 参与 IdleCafe Grid

欢迎网吧经营者、维护人员、开发者、测试人员和研究者。可以用中文或英文提交，不要求已有开发环境。English reports and pull requests are welcome.

| 如果你想…… | 请从这里开始 |
|---|---|
| 提问或核对门店流程 | [Q&A](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions/categories/q-a) |
| 讨论一个还不成熟的想法 | [Ideas](https://github.com/xinghemumu-glitch/idlecafe-grid/discussions/categories/ideas) |
| 提议修改架构、策略或验收条件 | [设计提案](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=proposal.yml) |
| 提交实测、复现失败或不同意见 | [实验报告](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=experiment.yml) |
| 报告工具、文档或兼容性问题 | [问题报告](https://github.com/xinghemumu-glitch/idlecafe-grid/issues/new?template=bug.yml) |
| 报告安全漏洞或数据暴露 | [私密渠道](SECURITY.md) |

## 认领与评审

1. 搜索已有讨论和任务。可以先看 [good first issue](https://github.com/xinghemumu-glitch/idlecafe-grid/labels/good%20first%20issue)。在任务下说明计划及手头的测试条件，不用透露门店身份。
2. 小修正可直接提交 PR。改变模型、隐私边界、跨机协议、授权或验收目标的改动，请先开 RFC，至少提供一种对照、反例和撤回方案。
3. Fork 仓库，从 `main` 分支建立主题分支，一次 PR 解决一个问题。请写清变更动机、测试环境、验证步骤和未验证项。
4. 维护者依据顾客体验、证据质量、实现复杂度和可复现性公开评审。接受、要求补证或拒绝提案时应记下理由和仍待解决的分歧。未通过的实验可以按负面结果合并。
5. 合并权限由仓库维护者管理。公开提案与提交不等于自动合并；不接受未获授权的驱动、模型文件、计费系统源码或顾客信息。

## 本地检查

在仓库根目录，Python 3.10+ 即可。全部检查均为离线标准库实现，不需要显卡、门店或外部依赖。

```powershell
python -m unittest discover -s tests -v
python tools/check_docs.py
python tools/stage_check.py --pool 40x6 20x14 --placement --counterexample
python tools/seat_state.py --check
python tools/protocol_sim.py --check
python tools/analyze_results.py --demo
python tools/replay.py examples/replay/seat38-overnight.jsonl --expect seat-38=ELIGIBLE
python tools/sim.py --scenario examples/sim/two_store.json --policy compare
git diff --check
```

工具说明、适用范围与局限见[离线工具与验证](tools/README.md)。新增工具应附合成场景与自动化测试，并明确区分「文件级下界筛查」「模拟」与「实测」。实验报告请用[模板](docs/result-template.md)，遵循[协议](docs/experiments.md)，可用 `python tools/analyze_results.py --check-record <文件>` 做结构与脱敏预检。公开合成样本、命令与聚合指标，不要提交原始日志、转储、真实地址、许可证密钥或凭证。新增依赖需说明来源、许可和必要性。

## 许可

提交者应有权贡献相应材料。除非事先明确另有约定，提交给项目的贡献按仓库的 [Apache-2.0](LICENSE) 条款提供。请尊重[社区约定](CODE_OF_CONDUCT.md)。
