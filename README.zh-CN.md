# aco_lw · 轻量本地视频 Agent

English: [README.md](README.md)

确定性编排器驱动本机 ComfyUI（FLUX.2 出图、FreeVideo / MiniMax H3 出视频）。本地 LLM（LM Studio，或用于 LM Studio 无法做提示缓存的模型的 MLX 服务）是可选的规划器，按需唤醒。候选在 Web 控制台或 Telegram 上审阅；所有内容按项目组织，每个项目有多个会话、共享的项目记忆和版本化的基准包。

- 运维：[`docs/runbook.zh-CN.md`](docs/runbook.zh-CN.md)

## 快速开始

```sh
uv sync
cp config.example.toml config.toml        # 可选：Telegram token、语言（language = "zh"）、端口
uv run va daemon                          # Worker + 规划器 + Telegram + 控制台
open http://127.0.0.1:8790                # 控制台（默认英文，顶栏 EN / 中文 切换）
```

当前要求：Apple Silicon Mac、运行中的 ComfyUI（含模板所需模型），以及可选的 LM Studio。一行命令安装 + 配置向导在阶段 5 提供。

## 结构

| 层 | 作用 |
|---|---|
| 编排器 | 唯一有副作用的组件：校验、内存门控、提交、轮询、收集、释放、崩溃安全的恢复 |
| Studio | 项目 → 轮次 → 任务；审阅决定（通过 / 重做 / 微调 / 打回 / 更改审阅结果）；基准包 |
| 规划器（可选） | 把自然语言翻译成经校验的参数；会话、项目记忆、对提示缓存友好的上下文 |
| 渠道 | Web 控制台与 Telegram 共用同一套操作 |

## 命令行

```sh
uv run va templates                                  # 模板、档位（✓ 已实测）、参数
uv run va round flux2-t2i -n 4 -p prompt="..."       # 排队一轮（由 daemon 执行）
uv run va status [任务ID] · va project list|new|use|done · va pack · va mode
uv run va recover · va release
uv run pytest · uv run ruff check
```

运行数据（SQLite、每任务 manifest 与产物、基准包、上传的参考图）在 `data/`，不进 git。

文档准备：[受限文件操作、下载、时钟与 PDF 工具](docs/document-tools.md)。

## Tab 插件与保险助手

[插件安装与激活](docs/tab-plugins.md) · [独立安省保险 Agent](packages/insurance-agent/README.md)。真实报价通过辅助式渠道获取，并显示各保险公司的市场覆盖率；可选浏览器代填，每一步都需批准。资料输入支持文字、图片和 PDF。启用保险标签时 ACO 会自动启动它的服务。

## 数据保护

Orchestrator 在执行可能把数据发到外部的工具调用（web_fetch、MCP、委派、联网命令）前会做检查：密钥和受保护路径直接拦截，个人信息和从本机数据读出的内容需要你批准。配置在 `policies.yaml` 的 `data_guard`，也可以接自己的 hook 命令。详见 [数据保护](docs/data-guard.md)。
