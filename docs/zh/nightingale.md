---
aside: false
---

# 接入夜莺（Nightingale）

更夫不替代夜莺的监控与告警判定，而是承接夜莺产生告警之后的降噪、值班、事件与 AI 分析。推荐接入方式是夜莺的 **Webhook 通知**。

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

## 第一步：获取更夫的 Webhook 地址

1. 更夫界面「Providers」→ 搜索 **Webhook** → 安装，实例名建议设为 `webhook`
2. 安装后复制生成的 Webhook URL（形如 `http://<更夫地址>:8080/alerts/event/webhook?provider_name=webhook`）

## 第二步：夜莺配置通知

夜莺 6.x / 7.x 均支持 HTTP 通知：

1. 「告警管理 → 通知规则 → 新增」，或「告警 → 通知媒介」按版本不同入口略有差异
2. 通知方式选择 **HTTP**，地址填入上一步的更夫 Webhook URL
3. 请求方法 `POST`，内容保持默认 JSON（夜莺会推送完整事件结构，更夫自动解析）
4. 保存并把该通知规则绑定到你的告警规则

推一条测试告警后，更夫「Alerts」页应出现 source 为 `webhook` 的告警。

## 第三步：启用更夫内置工作流模板

「Workflows → Templates」搜索「夜莺」，启用「**更夫 · 夜莺告警钉钉通知**」。

模板默认转发 `critical` / `warning` 级别，如需自定义过滤条件（例如只转发特定业务组），修改模板触发器中的 CEL 表达式：

```yaml
triggers:
  - type: alert
    cel: source.contains("webhook") && severity in ["critical", "warning"]
    # 只转发指定业务组示例：
    # cel: source.contains("webhook") && labels.busigroup.contains("支付")
```

## 常见问题

- **告警没进来**：先确认夜莺的 HTTP 通知日志有成功响应（更夫返回 `task_name` 即受理）；再查更夫「Alerts」页有无 source=webhook 的记录
- **想区分多个夜莺**：安装多个 Webhook provider 实例（如 `webhook-n9e-prod`、`webhook-n9e-pre`），更夫按 provider 实例区分来源
- **告警风暴**：夜莺侧已收敛仍量大时，在更夫设置页配置去重规则做二次聚合

## 相关

- 夜莺官方文档：https://n9e.github.io/
- 更夫去重与告警聚合：界面内「Deduplication」设置
