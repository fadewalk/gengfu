---
aside: false
---

# MCP 与 Agent Skill

更夫把「查告警、管事件、排值班、写工作流」开放给 AI Agent 生态，三层形态各司其职：

| 层 | 形态 | 适合谁 |
|---|---|---|
| Web 内嵌 | 全局更夫 AI 助手（右下角悬浮抽屉） | 所有 Web 用户，零配置 |
| MCP Server | 独立 `gengfu_mcp` 包（13 个工具） | Cursor / Claude Code / ZCode / Dify 等 MCP 客户端 |
| Agent Skill | `skills/` 下 3 个标准运维 Skill | 任何支持 Anthropic Skill 规范的 Agent |

- [独立 MCP Server（gengfu_mcp）](#独立-mcp-servergengfu_mcp)
- [3 个标准运维 Skill](#3-个标准运维-skill)
- [Web 端全局更夫 AI 助手](#web-端全局更夫-ai-助手)

## 独立 MCP Server（gengfu_mcp）

### 为什么独立成包

主仓 Keep 后端锁在 `pydantic ^1.10`（v1），而 MCP SDK（`mcp[cli]>=1.6`）依赖 pydantic v2，
两者无法共存于同一环境。因此 `gengfu_mcp/` 是独立 Python 包：核心逻辑层（`config` / `client` /
`yaml_builder` / `tools`）只依赖 `httpx` + `pyyaml`，未装 MCP SDK 也能导入并通过全部单测；
装上 SDK 后即可启动 Server。**务必用独立 venv 或 uv 工具环境安装，不要装进主仓后端环境。**

### 安装

```bash
# 方式一：pip（独立 venv）
python -m venv .venv-mcp && source .venv-mcp/bin/activate
pip install -e ./gengfu_mcp

# 方式二：uv 工具环境（隔离安装，不污染任何项目环境）
uv tool install ./gengfu_mcp
# 一次性运行（未发布 PyPI，需指定本地路径）：
uvx --from ./gengfu_mcp gengfu-mcp
```

### 环境变量

| 变量 | 回退 | 默认 | 说明 |
|---|---|---|---|
| `GENGFU_API_URL` | `KEEP_API_URL` | `http://localhost:8080` | 更夫 API 地址 |
| `GENGFU_API_KEY` | `KEEP_API_KEY` | — | 以 `X-API-KEY` 头认证 |
| `GENGFU_GROUP_ID` | — | — | 默认业务组（`X-Keep-Group-Id`） |
| `GENGFU_BEARER_TOKEN` | — | — | 以 `Authorization: Bearer` 头认证（二选一） |
| `GENGFU_TIMEOUT` | — | `30.0` | HTTP 超时秒数 |

### 启动（stdio 与 streamable-http）

```bash
# stdio（默认，供 Cursor / Claude Code / ZCode 等本地客户端拉起）
python -m gengfu_mcp --transport stdio
gengfu-mcp                          # 控制台入口等价

# Streamable HTTP（供 Dify / 远程接入，MCP 端点 http://127.0.0.1:8765/mcp）
python -m gengfu_mcp --transport streamable-http --host 127.0.0.1 --port 8765
```

未安装 `mcp` 时启动会输出 `pip install 'mcp[cli]>=1.6'` 中文提示并以退出码 2 结束，不裸抛 Traceback。

### 13 个工具清单

只读 / 排查类（安全放开）：

| 工具 | 对齐接口 | 说明 |
| --- | --- | --- |
| `gengfu_query_alerts` | `POST /alerts/query` | CEL 查询告警（cel/limit/offset） |
| `gengfu_list_incidents` | `GET /incidents` | 事件列表（status/severity/cel 过滤） |
| `gengfu_get_incident` | `GET /incidents/{id}` + `/alerts` | 事件详情 + 关联告警 |
| `gengfu_list_providers` | `GET /providers` | 已安装/关联集成，可选附目录 |
| `gengfu_list_workflows` | `POST /workflows/query` | CEL 查询工作流 |
| `gengfu_get_workflow_runs` | `GET /workflows/{id}/runs` | 执行历史 + 通过率/平均耗时 |
| `gengfu_get_oncall_status` | `GET /schedules` + `/schedules/{id}/preview` + `/ack/status` + `/ack/stats` | 值班综合状态（当前值班/排班预览/认领状态/MTTA） |
| `gengfu_list_templates` | `POST /workflows/templates/query` | 内置模板检索（默认只看官方 `gengfu-*` 模板） |

变更 / 执行类（`confirm: bool = False` 安全护栏）——未确认时**绝不调用写接口**，
返回 `requires_confirmation` + 动作摘要 + 预览，Agent 需向用户复述并获得确认后带 `confirm=True` 重试：

| 工具 | 对齐接口 | 说明 |
| --- | --- | --- |
| `gengfu_create_notification_workflow` | `POST /workflows/json`、可选 `POST /workflows/test` | 生成钉钉/企微/飞书通知工作流（含值班绑定、认领链接、超时升级），先预览后落库 |
| `gengfu_run_workflow` | `POST /workflows/{id}/run`、可选 `GET /workflows/runs/{execution_id}` | 手动触发工作流并回传 execution_id |
| `gengfu_update_incident` | `POST /incidents/{id}/status` `/severity` `/assign` `/enrich`、`PUT /incidents/{id}` | status/severity/assign/assignee/name/summary/enrich 七种动作 |
| `gengfu_invoke_provider_method` | `POST /providers/{id}/invoke/{method}` | 排障调用集成方法（有副作用，故加护栏） |
| `gengfu_trigger_ai_correlation` | `POST /ai/correlate?locale=` | 手动触发 AI 告警关联 |

另注册 3 个 MCP Prompts（`gengfu-triage-sop` / `gengfu-onboard-guide` / `gengfu-workflow-author-guide`）
与 3 个 Resources（`gengfu://tools/index`、`gengfu://config`、`gengfu://workflow-author-notes`）。

### 业务组隔离（X-Keep-Group-Id）

每个工具都有调用级 `group_id` 参数，优先级 **调用参数 > `GENGFU_GROUP_ID` 环境变量 > 不带组头（全域）**；
凭证权限仍由后端二次校验，无权访问返回 403 中文提示。建议给 AI 的专用 API Key 只授予目标业务组权限，实现最小授权。

### 客户端配置示例

Cursor（`~/.cursor/mcp.json` 或项目 `.cursor/mcp.json`）：

```json
{
  "mcpServers": {
    "gengfu": {
      "command": "python",
      "args": ["-m", "gengfu_mcp"],
      "cwd": "/path/to/keep",
      "env": {
        "GENGFU_API_URL": "http://localhost:8080",
        "GENGFU_API_KEY": "您的APIKey",
        "GENGFU_GROUP_ID": "可选-业务组ID"
      }
    }
  }
}
```

Claude Code / ZCode（stdio）：

```bash
claude mcp add gengfu -- python -m gengfu_mcp
zcode mcp add gengfu -- python -m gengfu_mcp
```

Streamable HTTP 方式（任一支持 URL 型 MCP 的客户端）：

```json
{
  "mcpServers": {
    "gengfu": { "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

Dify（工具 > MCP）：Endpoint URL 填 `http://<host>:8765/mcp`（先用 `--transport streamable-http` 拉起），
鉴权在服务进程环境变量配置 `GENGFU_API_KEY`。

## 3 个标准运维 Skill

`skills/` 目录提供三个面向 AI Agent 的操作技能，与 MCP Server 配套——**Skill 提供「怎么做」（SOP），
MCP 提供「能做啥」（工具）**。只装 Skill 不装 MCP 也能用：Agent 会按 SOP 直接调更夫 REST API。

| Skill | 用途 | 触发场景 |
| --- | --- | --- |
| `gengfu-onboard` | 10 分钟接入：告警源 + IM 渠道 + 通知工作流 + 测试告警 | 「接入更夫 / 配置告警通知 / 首次使用」 |
| `gengfu-triage` | 值班故障排查 SOP（告警→Incident→现场→值班/MTTA→四段式结论） | 「告警了 / 出故障了 / 值班应急」 |
| `gengfu-workflow-author` | 工作流 YAML 与 CEL 专家规范（渠道差异/oncall 函数/升级模板/SSRF） | 「写/改告警工作流、排查工作流报错」 |

安装（复制目录即可，详见 `skills/README.md`）：

```bash
# Claude Code（项目级）
mkdir -p .claude/skills && cp -r skills/gengfu-* .claude/skills/

# Cursor
mkdir -p .cursor/skills && cp -r skills/gengfu-* .cursor/skills/

# ZCode（项目级；个人全局用 ~/.zcode/skills/）
mkdir -p .zcode/skills && cp -r skills/gengfu-* .zcode/skills/
```

## Web 端全局更夫 AI 助手

不想配 MCP 的用户直接用 Web：任意页面**右下角悬浮抽屉**就是全局更夫 AI 助手，自然语言即可
查告警、看事件、问值班、查工作流执行历史。模型在「Settings → AI Configuration」里数据库化配置
（OpenAI 兼容接口，实测兼容 DeepSeek / GLM，见 [llm-compatibility-zh.md](https://github.com/fadewalk/gengfu/blob/main/docs/llm-compatibility-zh.md)）。

**写操作二次确认卡片**：助手可以代执行「通过通知向导创建工作流」「用模拟事件运行工作流」
「对未分配告警执行 AI 关联聚合」等写操作，但执行前必须弹出确认卡片，向你展示动作摘要与预览，
点确认后才真正落库/执行——与 MCP 侧的 `confirm=False` 护栏同一设计哲学。

## 相关

- [`gengfu_mcp/README.md`](https://github.com/fadewalk/gengfu/tree/main/gengfu_mcp) —— 工具参数、yaml_builder 生成规范与离线测试
- [`skills/README.md`](https://github.com/fadewalk/gengfu/tree/main/skills) —— Skill 安装与各客户端挂载说明
- [快速上手](/quickstart) · [效能大盘与告警订阅](/operations-and-subscriptions) · [值班排班路线](/oncall-roadmap)
