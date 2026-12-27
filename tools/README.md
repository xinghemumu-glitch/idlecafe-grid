# 离线容量筛查

[项目首页](../README.md) · [文件与字节数](../docs/evidence.md)

只用 Python 3.10 或更新版本的标准库。以仓库根目录为工作目录。无需显卡、网络或管理员权限。

```powershell
python tools/capacity.py --pool 40x6 20x14 --uplink-gbps 10 --desktop-gbps 1
python tools/capacity.py --pool 50x6
python -m unittest discover -s tests -v
```

- `--pool` 接受多个“台数x每台可用 GiB”。同组预算相同，允许 `12x5.5`。请先扣除系统、前台、推理运行时、KV 缓存和安全余量。仅统计有授权且可用的节点。
- `--uplink-gbps` 为服务器可分配的总出口速率，默认 10。`--desktop-gbps` 为每台终端的可用速率，默认 1。均为十进制 Gbit/s。
- `margin` = 预算之和减文件 GiB。`loss_margin` 再扣除预算最大的一台。负数表示按文件大小估算有缺口。正数仍需逐卡检查分片、算子与实际显存。最大节点退出后能否恢复，还取决于权重副本、KV 缓存和通信组。
- `ideal_transfer_s` 为从单一来源传一份完整文件集合，按所有节点完美并发、无缓存、无冗余的理想下限，向下取整到秒。计算为总字节 × 8 ÷ min(服务器出口, 台数 × 桌面速率) ÷ 10⁹。未计磁盘、协议开销、切分不均、交换机争用和计算时间，不能用于预测每秒 Token 数。

例如 `50x6` 有 300 GiB 预算。按本次锁定的文件大小，Q2_K 仍缺约 11.82 GiB，Q2_K_S 纸面上多约 22.45 GiB。它们是不同的精度变体，不能自行替换。以上示例没有测试模型运行。
