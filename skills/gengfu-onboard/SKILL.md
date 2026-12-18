---
name: gengfu-onboard
description: 更夫（Gengfu）10 分钟接入引导：接入夜莺/Prometheus/Zabbix 告警源与钉钉/企微/飞书通知渠道，创建值班通知工作流并推送测试告警验证。当用户要"接入更夫/接入告警/配置通知/首次使用更夫"时使用。
---

# 更夫 10 分钟接入引导

目标：告警源 → 通知渠道 → 值班通知工作流 → 测试告警验证，四步走完即可上线。

## 前置确认（1 分钟）

- 更夫后端可达（默认 `http://localhost:8080`），持有 API Key（`X-API-KEY`）或 Bearer Token；
- 若使用业务组隔离，记下 `group_id`（所有请求走 `X-Keep-Group-Id` 头，MCP 工具里用 `group_id` 参数）。

## 第 1 步：接入告警源（3 分钟）

任选 1~N 个来源，均在「集成」页安装（MCP 可用 `gengfu_list_providers` 查看现状）：

| 来源 | 安装方式 | 回调地址（推模式） |
| --- | --- | --- |
| 夜莺 Nightingale | 安装 nightingale provider | `POST {GENGFU_API_URL}/alerts/event/nightingale` |
| Prometheus | 安装 prometheus provider（Alertmanager webhook 指向更夫） | `POST {GENGFU_API_URL}/alerts/event/prometheus` |
| Zabbix | 安装 zabbix provider（Media type 配 webhook 脚本） | `POST {GENGFU_API_URL}/alerts/event/zabbix` |
| 通用 Webhook | 安装任意 provider 后用 webhook 事件 | `POST {GENGFU_API_URL}/alerts/event/webhook` |

事件端点鉴权用 API Key 头；`provider_name`/`provider_id` 查询参数可指定归属实例。

## 第 2 步：接入通知渠道（2 分钟）

| 渠道 | Provider 类型 | 关键参数 | 实例名建议 |
| --- | --- | --- | --- |
| 钉钉 | `dingtalk` | 群机器人 `access_token`（+ 可选加签 `secret`，SEC 开头） | `dingtalk` |
| 企业微信 | `wecom` | 群机器人 webhook key | `wecom` |
| 飞书 | `feishu` | 群机器人 webhook 地址 | `feishu` |

安装即调 `POST /providers/install`，body 含 `provider_id`（类型）、`provider_name`（实例名）、
认证字段。实例名建议与渠道同名——工作流里 `config: "{{ providers.dingtalk }}"` 直接引用。

## 第 3 步：建值班组与通知工作流（3 分钟）

1. 设置页「值班管理」创建值班组（名称即 `schedule_name`，成员含手机号；飞书 @ 需要邮箱）。
2. 用 MCP 工具生成工作流（**先预览再落库**）：

```
gengfu_create_notification_workflow(
  channel="dingtalk",            # dingtalk / wecom / feishu
  workflow_id="pay-critical-dingtalk",
  source_preset="prometheus",    # prometheus / zabbix / nightingale / webhook / all
  severities=["critical", "warning"],
  schedule_name="支付值班",       # 绑定值班组：自动 @ 当前值班人 + 附认领链接
  with_escalation=True,          # 同时生成 10 分钟一轮的超时升级工作流
  confirm=False,                 # ← 先预览 YAML 与警告
)
# 人工核对 YAML 与 warnings 后：
gengfu_create_notification_workflow(..., confirm=True)   # 落库 POST /workflows/json
```

渠道注意：**企微**带 @（值班人/at_mobiles/at_all）会降级为纯文本（丢 title 与 markdown）；
**飞书**用 `at_emails` 按邮箱 @，卡片头 `color` 按严重度红/橙/蓝。

## 第 4 步：推测试告警验证（1 分钟）

```
# 方式 A：手动触发工作流（会造一条最小测试告警事件）
gengfu_run_workflow(workflow_id="pay-critical-dingtalk", confirm=True)

# 方式 B：直接打事件端点（CLI）
curl -X POST "$GENGFU_API_URL/alerts/event/webhook" \
  -H "X-API-KEY: $GENGFU_API_KEY" -H "Content-Type: application/json" \
  -d '{"name":"接入验证","severity":"critical","environment":"test","source":["webhook"]}'
```

验证清单：
- [ ] IM 群收到卡片/markdown 消息，@ 到当前值班人；
- [ ] 消息内「认领这条告警」链接可点开并认领（`/ack/{token}` 免登录页）；
- [ ] `gengfu_query_alerts` 能查到该测试告警；
- [ ] `gengfu_get_workflow_runs(workflow_id=...)` 显示执行 success；
- [ ] （可选）不点认领链接，等 10 分钟确认升级工作流 @ 到第二顺位。

## 常见坑

- 钉钉 200 但 `errcode != 0`：多半是机器人安全设置的关键词/加签不匹配；
- 企微消息变纯文本：是 @ 触发的预期降级，不是 bug；
- 值班人为空：值班组成员未配置或 `rotation_starts_at` 早于当前时间；
- 认领链接 404：`KEEP_API_URL` 环境变量与实际访问地址不一致（链接基于它拼接）。
