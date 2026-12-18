---
aside: false
---

# 接入夜莺（Nightingale）

更夫不替代夜莺的监控与告警判定，而是承接夜莺产生告警之后的降噪、值班、事件与 AI 分析。推荐接入方式是夜莺的 **HTTP 通知直连更夫原生 `nightingale` Provider**（专用端点 `POST /alerts/event/nightingale`，自动解析夜莺事件结构与恢复闭合）；旧的通用 Webhook 接入方案也继续兼容。

本文按“总览 → 告警接入 → 规则聚合 → 工作流 → 值班 → Provider”展开；每张静态图都配有可缩放、可点选的交互版。

- [平台总体架构](#平台总体架构)
- [告警处理时序](#告警处理时序)
- [夜莺接入架构](#夜莺接入架构)
- [规则引擎与 Incident 聚合](#规则引擎与-incident-聚合)
- [工作流执行与失败处理](#工作流执行与失败处理)
- [值班认领与超时升级](#值班认领与超时升级)
- [Provider 适配矩阵](#provider-适配矩阵)
- [AI 关联建议与确认](#ai-关联建议与确认)

## 平台总体架构

更夫把告警接入、Provider 适配、去重与关联、Incident、工作流、值班认领和国内 IM 通知放在同一条主路径上。夜莺、Prometheus、Zabbix 等监控系统仍是告警源，更夫不替代监控判定；AI 分析通过 OpenAI 兼容接口接入国产模型，属于可选能力。

![更夫 Gengfu AIOps 告警平台总体架构](/images/gengfu-platform-architecture.svg)

[打开交互版总体架构图](./diagrams/gengfu-platform-architecture.html)

## 告警处理时序

这张图展开总体架构里「告警处理管线 → 规则引擎 → 工作流」之间的调用关系：夜莺 POST 进来后，API 先返回 `202`，Provider 解析原始体，后台管线做维护窗口、指纹去重、入库，再交给规则引擎聚合 Incident，最后由工作流执行通知。Redis/ARQ 是可选异步路径，Pusher 负责通知 UI 刷新，不阻塞主流程。

![更夫告警接入与处理时序](/images/gengfu-alert-flow-sequence.svg)

[打开交互版告警处理时序](./diagrams/gengfu-alert-flow-sequence.html)

## 夜莺接入架构

夜莺的告警通知进入更夫 API 后，先经过 Provider 适配与指纹去重，再写入告警/事件库；规则引擎把相关告警聚合为 Incident，工作流按 CEL 条件触发钉钉、企业微信或飞书通知。值班排班负责认领链接、MTTA 和超时升级检查。

![更夫 × 夜莺告警接入与处置架构](/images/gengfu-nightingale-architecture.svg)

[打开交互版架构图](./diagrams/gengfu-nightingale.html)

## 规则引擎与 Incident 聚合

告警入库不等于事件。规则引擎先按 `definition_cel` 在告警粒度过滤，再用 `grouping_criteria` 生成稳定的 `rule_fingerprint`；`threshold`、`create_on`、`require_approve` 决定 Incident 何时创建、复用或进入待审批。事件落库后通过 `send_workflow_event` 触发 `incident` 类型工作流，Pusher 只负责通知 UI 失效。

![更夫规则引擎与 Incident 聚合时序](/images/gengfu-incident-flow-sequence.svg)

[打开交互版 Incident 聚合时序](./diagrams/gengfu-incident-flow-sequence.html)

## 工作流执行与失败处理

工作流解决“命中之后做什么”。`WorkflowManager.insert_events` 先读取启用工作流并匹配 alert / incident 触发器，再把待执行项交给 `WorkflowScheduler`；`Step` 负责 `condition`、`vars`、`foreach`、`retry`、`continue_on_error` 等执行语义，最终调用 Provider 的 `notify` 或 `query`。执行记录绑定 workflow revision，状态收口为 `success`、`error` 或 `providers_not_configured`。

![更夫工作流执行与失败处理时序](/images/gengfu-workflow-flow-sequence.svg)

[打开交互版工作流执行时序](./diagrams/gengfu-workflow-flow-sequence.html)

## 值班认领与超时升级

值班排班按 `daily` / `weekly` 轮换解析当前成员；通知前创建 `AckRecord` 和 uuid4 一次性 token，IM 卡片直接带 `/ack/{token}` 免登录认领链接。`oncall_claimed` 与 `escalation_target` 供 interval 工作流判断“是否已认领、是否升级到下一顺位”，`/ack/stats` 则按值班组统计认领率和 MTTA。

![更夫值班认领与超时升级时序](/images/gengfu-oncall-flow-sequence.svg)

[打开交互版值班认领时序](./diagrams/gengfu-oncall-flow-sequence.html)

## Provider 适配矩阵

Provider 不只是 Webhook。仓库有 130 个 `*_provider` 目录，覆盖监控与可观测、国内协作与通知、事件与值班、自动化与工单、数据/队列/AI 五类；统一由 `ProvidersFactory` 按 `provider_type` 动态加载，`BaseProvider` 定义解析、格式化、通知和查询契约。夜莺已从「走通用 Webhook」升级为**原生 `nightingale` Provider**（`keep/providers/nightingale_provider/`），直接对接 `/alerts/event/nightingale` 专用端点。

![更夫 Provider 适配矩阵](/images/gengfu-provider-map.svg)

[打开交互版 Provider 适配矩阵](./diagrams/gengfu-provider-map.html)

## AI 关联建议与确认

AI 不自动建事件。`/incidents/ai/suggest` 把告警与拓扑交给 OpenAI 兼容模型，返回候选分组、原因、严重级别、推荐动作和置信度；建议按输入指纹哈希缓存，用户确认后走 `/incidents/ai/{id}/commit` 才真正创建 Incident。模型配置存数据库、API Key 存 SecretManager，DeepSeek、Ollama、vLLM 等国产/自托管模型都能接。

![更夫 AI 关联建议与确认时序](/images/gengfu-ai-suggestion-sequence.svg)

[打开交互版 AI 关联建议时序](./diagrams/gengfu-ai-suggestion-sequence.html)

## 接入方式一（推荐）：原生 nightingale Provider

更夫已内置**夜莺原生 Provider**，安装后获得专用端点 `POST /alerts/event/nightingale`，
夜莺事件结构自动解析、恢复事件自动闭合，无需再经过通用 Webhook。

### 第一步：安装 Provider 获取专属地址

1. 更夫界面「Providers」→ 搜索 **Nightingale** → 安装（无需填写任何认证信息，直接点「安装」）
2. 安装后获得夜莺专属 Webhook 地址：`http://<更夫地址>:8080/alerts/event/nightingale`

### 第二步：夜莺配置通知

夜莺 6.x / 7.x / 8.x 均支持 HTTP 通知：

1. 「告警管理 → 通知规则 → 新增」（v6 为「通知媒介」），通知媒介选择 **http**
2. 请求方法 `POST`，回调地址填入上一步的专属地址
3. 请求头携带 `X-API-KEY: <更夫 API Key>`（也支持带认证信息的地址变体）
4. 请求体保持夜莺默认事件 JSON（无需修改），保存并绑定到告警规则

推一条测试告警后，更夫「Alerts」页应出现 source 为 `nightingale` 的告警。

### 自动字段映射

| 夜莺字段 | 更夫侧映射 |
|---|---|
| `rule_name`（回退 `name` / `alertname`） | 告警名称 |
| `busigroup`（或 `group_name` / `tags_map.busigroup`） | `service` 与 `busigroup` 标签 |
| `cluster` | `environment` 与 `cluster` 标签 |
| `severity_s` / `severity`（数字 1/2/3、critical/warning/info 或 S1/S2/S3） | 更夫严重度 |
| `tags_map`（dict）+ `tags`（`["k=v", ...]` 列表或 `"k=v,..."` 字符串） | 合并进告警标签（统一小写键） |
| `trigger_time`（秒或毫秒均兼容） | 告警开始时间 |
| `is_recovered`（回退 `event_status` / `status`） | 触发/恢复状态；恢复与触发生成**相同指纹**，自动闭合对应告警 |

单条事件 dict、`{"event": {...}}` 与 `{"events": [...]}` 三种包装均可解析。

## 接入方式二（兼容）：通用 Webhook

旧的通用 Webhook 接入方案继续兼容，适合已部署的存量链路：

1. 更夫界面「Providers」→ 搜索 **Webhook** → 安装，实例名建议设为 `webhook`
2. 复制生成的 Webhook URL（形如 `http://<更夫地址>:8080/alerts/event/webhook?provider_name=webhook`），按原方式填入夜莺 HTTP 通知

**迁移对照**：Webhook 方式接入的告警 source 为 `webhook`，字段需靠夜莺默认模板透传；
迁移到原生 Provider 后 source 变为 `nightingale`，业务组/集群/恢复状态全部自动映射。
内置模板的触发条件已同时兼容两种来源（`source.contains("nightingale") || source.contains("webhook")`），
切换接入方式**无需改工作流**。

## 第三步：启用更夫内置工作流模板

「Workflows → Templates」搜索「夜莺」，启用「**更夫 · 夜莺告警钉钉通知**」。

模板默认转发 `critical` / `warning` 级别，如需自定义过滤条件（例如只转发特定业务组），修改模板触发器中的 CEL 表达式：

```yaml
triggers:
  - type: alert
    cel: (source.contains("nightingale") || source.contains("webhook")) && severity in ["critical", "warning"]
    # 只转发指定业务组示例：
    # cel: source.contains("nightingale") && labels.busigroup.contains("支付")
```

新用户也可以不选模板，直接用「Workflows → 通知向导」三步表单生成夜莺通知工作流（触发条件预设里就有 Nightingale）。

## 常见问题

- **告警没进来**：先确认夜莺的 HTTP 通知日志有成功响应（更夫返回 `202` 即受理）；再检查请求头是否携带 `X-API-KEY`；最后查更夫「Alerts」页有无 source=nightingale 的记录
- **想区分多个夜莺**：安装多个 Nightingale（或 Webhook）provider 实例（如 `nightingale-prod`、`nightingale-pre`），更夫按 provider 实例区分来源
- **告警风暴**：夜莺侧已收敛仍量大时，在更夫设置页配置去重规则做二次聚合；也可用 `scripts/simulate_gengfu_storm.py --scenario nightingale` 模拟夜莺业务组格式的级联告警做演练

## 相关

- 夜莺官方文档：https://n9e.github.io/
- 更夫去重与告警聚合：界面内「Deduplication」设置
