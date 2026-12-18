---
name: gengfu-workflow-author
description: 更夫（Gengfu）工作流与 CEL 编写专家规范：dingtalk/wecom @降级/feishu color 与 at_emails、6 个 keep.oncall_* 值班函数签名、triggers[].cel 与 actions[].if 语法差异、自愈 http SSRF 限制。当用户要"写告警工作流/改通知模板/排查工作流报错/写 CEL"时使用。
---

# 更夫工作流与 CEL 专家规范

## 工作流 YAML 骨架

```yaml
workflow:
  id: my-workflow-id            # 字母数字开头，可含 .-_，全局唯一
  name: 更夫 · XX通知
  description: 一句话说明用途与前置条件
  triggers:
    - type: alert               # alert / interval / manual ...
      cel: severity in ["critical", "warning"]
  actions:
    - name: notify-xx
      if: '...'                 # 可选，CEL（见下）
      provider:
        type: dingtalk          # dingtalk / wecom / feishu / http / ...
        config: "{{ providers.dingtalk }}"   # 引用已安装实例名
        with: { ... }           # provider.notify 的关键字参数
```

投递方式：`POST /workflows/json`，body 是 **raw YAML 文本**（不是 JSON，尽管路径
带 /json）；`POST /workflows` 走 multipart 文件上传，二者等价。更新已有工作流用
`PUT /workflows/{id}`（provisioned 工作流禁止改）。

## 三大通知渠道差异（高频踩坑）

| 能力 | dingtalk | wecom | feishu |
| --- | --- | --- | --- |
| 消息体 | markdown（`title` + `message`） | markdown；带 @ 降级纯文本 | 交互卡片 markdown（`title` + `message`） |
| @ 方式 | `at_mobiles`（list/逗号串）+ `at_all` | `at_mobiles` + `at_all`（**触发降级**） | **`at_emails`**（严禁 at_mobiles，无效！） |
| 特色参数 | `link_url`/`link_text`（查看详情） | `link_url`（纯文本时裸链接） | `color`：卡片头色 blue/red/orange/yellow… |

**企微降级规则（务必告知用户）**：`at_mobiles`/`at_all` 任一非空 → 消息切为
`text` 类型，`title` 失效、markdown 不渲染、链接变裸文本。需要 @ 又要排版时，
把关键信息放正文第一行。

**飞书配色建议**：critical→`red`，high/warning→`orange`，info/low→`blue`。

## 6 个 keep.oncall_* 值班函数（CEL 内置）

| 函数签名 | 返回 | 说明 |
| --- | --- | --- |
| `keep.oncall_current(schedule_name)` | str | 当前值班人姓名 |
| `keep.oncall_phone(schedule_name)` | str | 当前值班人手机号 |
| `keep.oncall_email(schedule_name)` | str | 当前值班人飞书邮箱 |
| `keep.oncall_ack_link(schedule_name, alert_name="")` | str | 生成免登录认领链接 `/ack/{token}`，放消息里 |
| `keep.oncall_claimed(schedule_name, within_minutes=30)` | bool | 最近 N 分钟是否有人认领（升级判断用） |
| `keep.oncall_escalation_phone(schedule_name, timeout_minutes=30)` | str | 超时未认领时应升级到的成员手机号（另有 `..._email` 同签名） |

在 Jinja 里引用（注意嵌套引号，外层 `{{ }}` 内用 `\"`）：

```yaml
message: |
  > 值班人: {{ keep.oncall_current("支付值班") }}
  **[✓ 认领这条告警]({{ keep.oncall_ack_link("支付值班", alert.name) }})**
at_mobiles: "{{ keep.oncall_phone(\"支付值班\") }}"     # 渲染产物为串，provider 会归一化
```

飞书把 `at_mobiles` 换成 `at_emails: "{{ keep.oncall_email(\"支付值班\") }}"`。

## triggers[].cel vs actions[].if 语法差异

- `triggers[].cel`：**纯 CEL**，直接作用于告警上下文字段：
  `severity in ["critical", "warning"] && source.contains("zabbix") && environment == "production"`。
- `actions[].if`：同为 **CEL 判断**，但更夫示例常写成先渲染再比较的形式：
  `if: "{{ severity }} == critical"`（Jinja 先展开为字面量再按 CEL 求值）。
  两种写法都可用；含 `keep.oncall_*` 函数的条件（如升级判断）只能放 `actions[].if`：
  `if: 'not keep.oncall_claimed("支付值班", 30)'`。
- CEL 字符串一律双引号，单引号部分场景可用但保持双引号最稳；字符串内 `"`/`\` 需转义。

## 超时升级工作流模板（标准范式）

```yaml
triggers:
  - type: interval
    interval: 10m
actions:
  - name: escalate
    if: 'not keep.oncall_claimed("支付值班", 30)'
    provider:
      type: dingtalk
      config: "{{ providers.dingtalk }}"
      with:
        title: "⚠️ 值班升级：告警超时无人认领"
        message: |
          当前值班: {{ keep.oncall_current("支付值班") }}
          升级应答: {{ keep.oncall_escalation_phone("支付值班", 30) }}
        at_mobiles: "{{ keep.oncall_escalation_phone(\"支付值班\", 30) }}"
```

## 自愈 http 步骤的 SSRF 限制

`http` provider（自愈/富化请求）内置 URL 黑名单，命中直接报
`URL is blacklisted`：

`metadata.google.internal`、`metadata.internal`、`169.254.169.254`、`localhost`、
`googleapis.com`

即：不能打云元数据端点、本机回环与 googleapis；自愈目标必须是可公网/集群内可达的
白名单式地址。写自愈工作流时先确认目标 URL 不在黑名单内。

## 调试与验证

1. 生成后先 `POST /workflows/test`（body `{"workflow_raw": "<yaml>", "type": "alert",
   "body": {...最小告警}}`）做试运行，不落库即可看渲染结果与日志；
2. 落库后用 `GET /workflows/{id}/runs` 看执行历史、`GET /workflows/runs/{execution_id}`
   看单次执行日志与 results；
3. CEL 报 `Error parsing CEL expression` → 大概率是引号/括号问题，先本地 lint；
4. 通知没发出去 → 看该次执行的 error 字段与 provider 日志（`GET /providers/{id}/logs`）。
