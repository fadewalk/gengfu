---
aside: false
---

# 效能大盘与告警订阅

更夫不只是把告警发出去，还回答两个运营问题：**通知配置有多省事**（通知模板向导）、
**每个用户能不能只收到自己关心的告警**（个人订阅），以及**整套链路跑得怎么样**（效能运营大盘）。
本文对应界面入口：「Workflows → 通知向导」、「`/subscriptions` 订阅页」与「`/operations` 效能大盘页」。

- [通知模板向导](#通知模板向导)
- [个人告警订阅](#个人告警订阅)
- [效能运营大盘](#效能运营大盘)

## 通知模板向导

工作流 YAML 能力完整但手写门槛高。通知向导把最常见的「告警来了 → 通知到人 → 没人认领就升级」
链路做成**三步表单**，全程免手写 YAML/CEL：

1. **触发条件**：选预设来源（Nightingale / Prometheus / Zabbix 等）与严重度，
   需要更精细时切换到手写 CEL（服务端实时校验语法）；
2. **渠道与收件人**：钉钉 / 企业微信 / 飞书（自动列出已安装的 IM Provider 实例），
   可选绑定值班组并勾选「超时未认领自动升级」；
3. **预览与保存**：先预览生成的完整工作流 YAML，确认后一键保存。

保存时会生成**主通知工作流**，勾选升级时还会同时生成**伴生升级工作流**
（interval 定时检查未认领则通知下一顺位/全组），两条工作流在列表中成对出现、可独立启停。

对应后端接口：`GET /notification-wizard/meta`（来源/渠道/已装 IM/值班组元数据）、
`POST /notification-wizard/preview`（仅预览不落库）、`POST /notification-wizard/create`（落库，支持 `X-Keep-Group-Id` 组隔离）。

> 小贴士：向导产物就是标准工作流，之后可以在工作流编辑器里继续改——向导负责起步，不锁死能力。

## 个人告警订阅

管理员的工作流通知的是「组」，订阅解决的是「**我**」：普通用户无需任何管理员权限，
在 `/subscriptions` 页即可自助创建「我关心哪类告警、发到我哪个渠道、什么时段别打扰」。

**创建一条订阅**：

1. 「Subscriptions → 新建订阅」，填写名称与过滤条件（CEL，表单会实时调用
   `POST /subscriptions/validate-cel` 校验语法，写错立刻标红）；
2. 选渠道：钉钉 / 企业微信 / 飞书 / Webhook（四选一，可指定已安装的 Provider 实例名，
   不指定则自动用该渠道首个已安装实例）；
3. 按渠道填 @ 信息（见下表）；可选配置**静默时段**（如 `23:00 - 07:30`），
   静默期内命中的告警直接跳过不推送（不会补发，统计口径见分发器 `skipped_quiet`）。

**各渠道推送差异**：

| 渠道 | @ 方式 | 说明 |
|---|---|---|
| 钉钉 | `at_mobiles` 手机号 | markdown 消息 + @ 指定人 |
| 企业微信 | `at_mobiles` 手机号 | @ 时 Provider 自动降级纯文本（企微 markdown @ 限制） |
| 飞书 | `at_emails` 邮箱 | 卡片消息按严重度配色（lark_md），无需手机号 |
| Webhook | 无 | POST JSON：标题、正文、订阅名、订阅人邮箱与命中的事件列表 |

**静默时段与时区**：静默窗口按 `Asia/Shanghai`（东八区）本地时间计算，**支持跨午夜**
（如 `23:00 - 07:30`），时区不合法时自动回退东八区。

对应接口：`GET /subscriptions`、`POST /subscriptions`、`PUT /subscriptions/{id}`、
`DELETE /subscriptions/{id}`、`POST /subscriptions/{id}/toggle`、`POST /subscriptions/validate-cel`。

## 效能运营大盘

`/operations` 页是给值班负责人与 SRE 主管的运营视图，回答「降噪做得怎么样、恢复有多快、
哪个值班组响应最好、谁在制造噪音」。后端只有一个聚合接口：

```bash
# 统计窗口 7 天（days 可选 1..90，服务端钳制）
curl -H "X-API-KEY: <key>" "http://localhost:8080/analytics/summary?days=7"

# 业务组隔离：透传 X-Keep-Group-Id 后只统计该组 + 租户级（无组）数据
curl -H "X-API-KEY: <key>" -H "X-Keep-Group-Id: <组ID>" \
  "http://localhost:8080/analytics/summary?days=7"
```

**三级降噪漏斗**（`noise_reduction` 字段）：

```
原始告警事件（raw_alerts，Alert 行数）
        │  指纹去重（unique_fingerprints，LastAlert）
        ▼
去重后告警（dedup_saved = 去重省掉的事件数）
        │  规则引擎收敛（incidents_count，Incident 数）
        ▼
最终事件
```

配套指标：`dedup_compression_rate`（去重压缩率）、`overall_reduction_rate`（综合事件收敛降噪率）、
`noise_reduction_rate`（噪声降低率；尚未做事件收敛时自动退化为去重口径）。

**其余关键板块**：

- **MTTR**（`incidents.avg_mttr_seconds`）：已恢复事件的平均存活时长，含 resolved/unresolved 计数；
- **值班响应**（`oncall`）：通知总量、认领量、超时未认领量、认领率、全局 MTTA，
  以及 `by_schedule` 值班组 MTTA/认领率排行（按认领率降序）；
- **高频噪源 Top 5**（`top_noisy_alerts`）：窗口内触发次数最多的告警名及占比——治理告警风暴的第一入口；
- **每日趋势与来源分布**（`daily_trend` / `provider_distribution`）：告警量、事件量与分渠道来源的逐日走势。

想快速造出可观测的数据？用内置演练脚本一键推送约 36 条中文级联故障风暴
（`python scripts/simulate_gengfu_storm.py --check-health --create-rule --scenario all`），
再到 `/operations` 看漏斗与 MTTR 的实时变化，详见[快速上手](/quickstart)。

## 相关

- [快速上手](/quickstart) —— 10 分钟跑通部署到钉钉通知
- [值班排班路线](/oncall-roadmap) —— MTTA 背后的排班/认领/升级设计
- [接入夜莺](/nightingale) —— 告警源接入（含原生 Provider 字段映射）
