# results/ · 实验记录

[项目首页](../README.md) · [实验协议](../docs/experiments.md) · [记录模板](../docs/result-template.md)

本目录用于存放经授权产生的实验记录与工具输出。**当前没有门店实测数据。**

- 实测记录按 [记录模板](../docs/result-template.md) 撰写，命名建议 `<日期>-<实验编号>-<匿名代号>.md`。
- 离线工具的演示数据放在 [examples/](../examples/)，不要当作实验结果引用。
- 提交前移除：门店名称/地址/IP、设备序列号、账号、密钥、顾客信息、原始日志与转储。只保留匿名聚合指标、可复现命令与失败说明。
- `tools/check_docs.py` 会递归检查本目录中的 Markdown 链接与代码块。
