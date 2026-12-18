# 更夫 MCP Server（gengfu-mcp）

更夫（Gengfu，基于 Keep 的告警值班平台）的官方 MCP Server。把告警查询、事件处置、
工作流编排、值班状态聚合为 13 个高价值工具，供 Cursor / Claude Code / ZCode / Dify
等 MCP 客户端直接调用。

**分层设计**：核心逻辑层（`config` / `client` / `yaml_builder` / `tools`）只依赖
`httpx` + `pyyaml`，未安装 `mcp` SDK 也能导入运行并通过全部单测；装上
`mcp[cli]>=1.6` 后即可启动 stdio / streamable-http MCP Server。

## 工具清单（13 个）

### 只读 / 排查类（安全放开）

| 工具 | 对齐接口 | 说明 |
| --- | --- | --- |
| `gengfu_query_alerts` | `POST /alerts/query` | CEL 查询告警（cel/limit/offset） |
| `gengfu_list_incidents` | `GET /incidents` | 事件列表（status/severity/cel 过滤） |
| `gengfu_get_incident` | `GET /incidents/{id}` + `/alerts` | 事件详情 + 关联告警 |
| `gengfu_list_providers` | `GET /providers` | 已安装/关联集成，可选附目录 |
| `gengfu_list_workflows` | `POST /workflows/query` | CEL 查询工作流 |
| `gengfu_get_workflow_runs` | `GET /workflows/{id}/runs` | 执行历史 + 通过率/平均耗时 |
| `gengfu_get_oncall_status` | `GET /schedules` + `/schedules/{id}/preview` + `/ack/status` + `/ack/stats` | 值班综合状态（当前值班/排班预览/认领状态/MTTA） |
| `gengfu_list_templates` | `POST /workflows/templates/query` | 内置模板检索（`only_gengfu` 默认只看官方模板） |

### 变更 / 执行类（`confirm: bool = False` 安全护栏）

未确认时**绝不调用写接口**，返回
`{"requires_confirmation": True, "action_summary", "preview", "next_step"}`。

| 工具 | 对齐接口 | 说明 |
| --- | --- | --- |
| `gengfu_create_notification_workflow` | `POST /workflows/json`（raw YAML）、可选 `POST /workflows/test` | 生成钉钉/企微/飞书通知工作流（含值班绑定、认领链接、超时升级），先预览后落库 |
| `gengfu_run_workflow` | `POST /workflows/{id}/run`、可选 `GET /workflows/runs/{execution_id}` | 手动触发工作流并回传 execution_id |
| `gengfu_update_incident` | `POST /incidents/{id}/status` `/severity` `/assign` `/enrich`、`PUT /incidents/{id}` | status/severity/assign/assignee/name/summary/enrich 七种动作 |
| `gengfu_invoke_provider_method` | `POST /providers/{id}/invoke/{method}` | 排障调用集成方法（write:providers，有副作用，故加护栏） |
| `gengfu_trigger_ai_correlation` | `POST /ai/correlate?locale=` | 手动触发 AI 告警关联（write:alert） |

另注册 3 个 MCP Prompts（`gengfu-triage-sop` / `gengfu-onboard-guide` /
`gengfu-workflow-author-guide`）与 3 个 Resources（`gengfu://tools/index`、
`gengfu://config`、`gengfu://workflow-author-notes`）。

## 环境变量

| 变量 | 回退 | 默认 | 说明 |
| --- | --- | --- | --- |
| `GENGFU_API_URL` | `KEEP_API_URL` | `http://localhost:8080` | 更夫 API 地址 |
| `GENGFU_API_KEY` | `KEEP_API_KEY` | — | 以 `X-API-KEY` 头认证 |
| `GENGFU_BEARER_TOKEN` | — | — | 以 `Authorization: Bearer` 头认证 |
| `GENGFU_GROUP_ID` | — | — | 默认业务组（`X-Keep-Group-Id`） |
| `GENGFU_TIMEOUT` | — | `30.0` | HTTP 超时秒数 |

### `X-Keep-Group-Id` 安全边界

更夫的多业务组隔离依赖 `X-Keep-Group-Id` 请求头：每个工具都有调用级 `group_id`
参数，优先级 **调用参数 > `GENGFU_GROUP_ID` > 不带组头（全域）**。凭证的
preset/组权限仍由后端 `check_group_access` 二次校验，无权访问时返回 403 中文提示。
建议给 AI 的专用 API Key 只授予目标业务组权限，实现最小授权。

## 启动

```bash
# 安装（含 MCP 协议层）
pip install -e ./gengfu_mcp        # 或 pip install 'mcp[cli]>=1.6'

# stdio（默认）
python -m gengfu_mcp --transport stdio
gengfu-mcp                          # 控制台入口等价

# Streamable HTTP
python -m gengfu_mcp --transport streamable-http --host 127.0.0.1 --port 8765
# MCP 端点: http://127.0.0.1:8765/mcp
```

未安装 `mcp` 时启动会输出 `pip install 'mcp[cli]>=1.6'` 中文提示并以退出码 2 结束，
不会裸抛 Traceback。

## 客户端配置示例

### Cursor（`~/.cursor/mcp.json` 或项目 `.cursor/mcp.json`）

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

### Claude Code / ZCode

```bash
claude mcp add gengfu -- python -m gengfu_mcp
# 或 ZCode（zcode mcp add <name> -- <command>）
zcode mcp add gengfu -- python -m gengfu_mcp
```

Streamable HTTP 方式：

```json
{
  "mcpServers": {
    "gengfu": { "url": "http://127.0.0.1:8765/mcp" }
  }
}
```

### Dify（工具 > MCP）

- Endpoint URL: `http://<host>:8765/mcp`（先用 `--transport streamable-http` 拉起）
- 鉴权走更夫侧 API Key：在服务进程环境变量配置 `GENGFU_API_KEY`。

## 通知工作流生成规范（yaml_builder 内置）

- 渠道：`dingtalk`（markdown + `at_mobiles`）/ `wecom`（带 @ 自动降级纯文本，
  生成器显式 warning）/ `feishu`（卡片 `color` + `at_emails`，绝不用 at_mobiles）。
- 值班绑定：自动注入 `keep.oncall_current` / `keep.oncall_ack_link` /
  `keep.oncall_phone`（飞书用 `keep.oncall_email`）。
- 超时升级：`interval 10m` + `if: not keep.oncall_claimed('值班组', 30)` +
  `keep.oncall_escalation_phone/email`。
- 输入校验：非法渠道/严重度/空 ID 直接拒绝；CEL 字符串统一引号转义防注入。

## 测试

```bash
.venv/bin/python -m pytest gengfu_mcp/tests/test_tools.py -q
.venv/bin/python -m py_compile gengfu_mcp/*.py
```

测试使用 `httpx.MockTransport` 完全离线，无需真实更夫服务。
