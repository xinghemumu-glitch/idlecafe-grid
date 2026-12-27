# 证据、版本与已知限制

[首页](../README.md) · [估算工具](../tools/README.md) · [风险登记](risks.md)

核对日期为 2026-12-28（北京时间）。模型仓库使用不可变提交链接。厂商条款、文档和软件可能更新，生产评审应归档当时适用的版本。

## 固定模型清单

| 实验代号 | 快照与筛选条件 | 分片 | 文件字节总和 | 约 GiB |
|---|---|---:|---:|---:|
| upstream | [原始仓库](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/tree/1589ebaad349c28fa53ee02584ff0b48c1728522) 根目录 model-*.safetensors | 48 | 510,296,712,944 | 475.25 |
| Q2_K | [ggml-org](https://huggingface.co/ggml-org/DeepSeek-V4.1-Flash-1214-GGUF/tree/61663b492029b3c2211d7f978bcd46767ed491b1) 名称中精确匹配 Q2_K- | 6 | 334,819,290,272 | 311.82 |
| Q2_K_S | 同一 GGUF 快照，精确匹配 Q2_K_S- | 6 | 298,014,272,672 | 277.55 |

来源为 Hugging Face 文件元数据，按文件长度求和，未下载权重或声称已验证每片内容。GGUF 的 [.src_sha](https://huggingface.co/ggml-org/DeepSeek-V4.1-Flash-1214-GGUF/blob/61663b492029b3c2211d7f978bcd46767ed491b1/.src_sha) 指向同一原始提交。表中不计分词器、索引、独立视觉投影、辅助推理文件或框架内存。1 GiB = 1,073,741,824 字节，1 GB = 1,000,000,000 字节。

[原始配置](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214/blob/1589ebaad349c28fa53ee02584ff0b48c1728522/config.json) 的 `text_config` 中包含 40 层、隐藏维度 5120、384 个路由专家、每 Token 选取 6 个路由专家和 1 个共享专家。配置上限不代表门店可提供的上下文长度。权重能够放入总显存也不能证明单层可切分、算子兼容或满足延迟目标。

### 自行核对文件元数据

以下 PowerShell 7 代码只读公开清单，不拉取权重。检查提交标识与分片个数，再对照字节数。

```powershell
$base = 'https://huggingface.co/api/models'
$up = Invoke-RestMethod "$base/deepseek-ai/DeepSeek-V4.1-Flash-1214/revision/1589ebaad349c28fa53ee02584ff0b48c1728522?blobs=true"
$gg = Invoke-RestMethod "$base/ggml-org/DeepSeek-V4.1-Flash-1214-GGUF/revision/61663b492029b3c2211d7f978bcd46767ed491b1?blobs=true"
$up.sha
$gg.sha
$up.siblings | Where-Object rfilename -Like 'model-*.safetensors' | Measure-Object size -Sum
foreach ($kind in 'Q2_K', 'Q2_K_S') {
    $gg.siblings | Where-Object rfilename -Like "DeepSeek-V4.1-Flash-1214-$kind-*.gguf" | Measure-Object size -Sum
}
```

## 实现约束

| 资料 | 它能说明什么 | 仍需验证 |
|---|---|---|
| [Microsoft GPU 引擎说明](https://devblogs.microsoft.com/directx/gpus-in-the-task-manager/)与[显存预算](https://learn.microsoft.com/en-us/windows/win32/api/dxgi1_4/ns-dxgi1_4-dxgi_query_video_memory_info) | 不同 GPU 引擎和动态预算需要分别观察 | 前台体验与资源退让时间 |
| [CUDA 异步执行](https://docs.nvidia.com/cuda/cuda-programming-guide/02-basics/asynchronous-execution.html) | 低优先级不能强制抢占已执行的工作 | 算子切片、短任务与进程退出策略 |
| [vLLM 安装要求](https://docs.vllm.ai/en/stable/getting_started/installation/gpu/)与[多机部署](https://docs.vllm.ai/en/stable/serving/parallelism_scaling/) | 原生 Windows 不是官方支持路径，多机受通信条件约束 | 本项目限定的 Windows 与千兆环境 |
| [llama.cpp RPC 说明](https://github.com/ggml-org/llama.cpp/blob/master/tools/rpc/README.md) | 上游说明其处于概念验证阶段，并警告开放网络与敏感环境风险 | 仅在隔离实验室评估，不作为生产部署方案 |
| [Windows 10 生命周期](https://learn.microsoft.com/zh-cn/lifecycle/products/windows-10-home-and-pro) | 不同版本需要逐一核实更新和支持状态 | 无盘镜像、驱动和安全补丁是否符合要求 |

关于计费和无盘系统的厂商资料见[门店适配](site.md)。引用产品文档不意味着已经对接、获得授权或者通过兼容性认证。
