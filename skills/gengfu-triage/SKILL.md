---
name: gengfu-triage
description: 更夫（Gengfu）值班故障排查 SOP：拉高危告警 → 查关联 Incident → 调 Provider 方法查现场 → 查当前值班与 MTTA，输出「疑似根因 / 影响面 / 建议动作 / 需确认写操作」。当用户报告"告警了/出故障了/值班排查/应急响应"时使用。
---

# 更夫值班故障排查 SOP

按顺序执行 4 个阶段，最终输出四段式结论。所有查询走 MCP 只读工具（无副作用），
写操作必须走「需确认写操作」清单，由人拍板后再 `confirm=True` 执行。

## 阶段 1：拉高危告警（1 分钟）

```
gengfu_query_alerts(cel='severity in ["critical", "high"] && status == "firing"', limit=20)
```

- 典型 CEL：按环境 `environment == "production"`、按服务 `service.contains("pay")`、
  按来源 `source.contains("prometheus")`；
- 记录：fingerprint、name、environment、service、lastReceived、severity；
- 若告警量大，先按 `service`/`environment` 聚类再继续。

## 阶段 2：查关联 Incident（2 分钟）

```
gengfu_list_incidents(status="firing", severity="critical,high", limit=10)
gengfu_get_incident(incident_id="<uuid>", include_alerts=True)
```

- Incident 聚合了同根因告警：看 `sources`、`affected_services`、`alerts_count`、
  关联告警的时间线（首发时间 = 疑似故障起点）；
- 没有 Incident 时可用 `gengfu_trigger_ai_correlation(confirm=True)`（需人工确认）
  对未分组告警做 LLM 关联。

## 阶段 3：调 Provider 方法查现场（3 分钟）

```
gengfu_invoke_provider_method(
  provider_id="<prometheus 实例 id>",      # 先 gengfu_list_providers 查
  method="query_prometheus_alerts",        # 各 Provider 方法名不同
  params={...},                            # 方法关键字参数
  confirm=True,                            # write:providers，需人工确认
)
```

- 用途：查 Prometheus 指标/Zabbix 主机/夜莺现场数据、重启自愈前的状态复核；
- 该接口可能对外部系统产生副作用（如触发动作），务必让人确认后再执行；
- 辅助：`gengfu_get_workflow_runs(workflow_id=...)` 看通知/自愈工作流是否执行成功、
  `gengfu_list_workflows(cel='name.contains("自愈")')` 找自愈链路。

## 阶段 4：查当前值班与 MTTA（1 分钟）

```
gengfu_get_oncall_status(schedule_name="支付值班", include_preview_days=0, stats_days=30)
```

- 返回：当前值班人（`current_oncall`）、最近 30 分钟认领状态（`ack_status.claimed`）、
  认领率与 MTTA（`ack_stats.mtta_seconds`）；
- 无人认领且超窗口 → 提示触发升级（升级工作流会自动 @ 下一顺位）。

## 输出模板（必填四段）

```
## 排查结论：<一句话定性>

**疑似根因**：<服务/组件/变更点，附证据 file 或告警指纹>
**影响面**：<环境 × 服务 × 告警数 × 首发时间，来自 Incident>
**建议动作**：<止血/回滚/扩容/忽略，按优先级排列>
**需确认写操作**：
1. gengfu_update_incident(incident_id=..., action="status", value="acknowledged", confirm=True)
2. gengfu_invoke_provider_method(provider_id=..., method="<动作>", confirm=True)
```

## 纪律

- 未列进「需确认写操作」的，一律不调 confirm=True；
- 止血完成后建议把 Incident 置 `acknowledged`，恢复后置 `resolved`（附 comment）；
- 复盘时用 `gengfu_get_oncall_status` 的 MTTA 数据评估响应时效。
